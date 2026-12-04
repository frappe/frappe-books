"""Invoice return validation and the original invoice's return status."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.model.mapper import get_mapped_doc
from frappe.utils import flt

from frappe_books.accounting.money import as_decimal, currency_unit, sum_decimal
from frappe_books.inventory.stock import parse_serial_numbers
from frappe_books.settings import require_feature

# The row field that links a return row to the original row it takes back, as ERPNext names it.
RETURN_LINK_FIELDS = {
	"Books Sales Invoice": "sales_invoice_item",
	"Books Purchase Invoice": "purchase_invoice_item",
	"Books Delivery Note": "dn_detail",
	"Books Purchase Receipt": "purchase_receipt_item",
}


def map_return(invoice_doctype, invoice_name):
	"""Return an unsaved credit note or purchase return for the whole invoice."""
	require_feature("enable_invoice_returns")
	meta = frappe.get_meta(invoice_doctype)
	item_doctype, tax_doctype = (meta.get_field(fieldname).options for fieldname in ("items", "taxes"))
	link_field = RETURN_LINK_FIELDS[invoice_doctype]
	return get_mapped_doc(
		invoice_doctype,
		invoice_name,
		{
			invoice_doctype: {
				"doctype": invoice_doctype,
				"validation": {"docstatus": ["=", 1]},
				"field_map": {"name": "return_against"},
				"field_no_map": [
					"posting_date",
					"posting_time",
					"coupon_code",
					"make_auto_payment",
					"redeem_loyalty_points",
					"loyalty_points",
				],
			},
			item_doctype: {"doctype": item_doctype, "field_map": {"name": link_field}},
			tax_doctype: {"doctype": tax_doctype},
		},
		postprocess=_prepare_return,
	)


def _prepare_return(invoice, credit_note):
	if invoice.return_against:
		frappe.throw(_("Create a return from the original invoice."))
	if invoice.is_fully_returned:
		frappe.throw(_("This invoice is already fully returned."))
	return_unreturned_rows(invoice, credit_note)
	_negate_actual_charges(credit_note.taxes)
	credit_note.calculate()


def sold_rates(return_doc):
	"""Map (item, unit) to the rate the original invoice sold it at, the highest where it sold at several."""
	item_doctype = return_doc.meta.get_field("items").options
	rows = frappe.get_all(
		item_doctype,
		filters={"parent": return_doc.return_against, "parenttype": return_doc.doctype},
		fields=["item_code", "uom", "price_list_rate"],
	)
	rates = {}
	for row in rows:
		key = (row.item_code, row.uom)
		rates[key] = max(rates.get(key, 0), as_decimal(row.price_list_rate))
	return rates


def _negate_actual_charges(taxes):
	"""A return gives back its original's actual charges, as ERPNext maps them."""
	for tax in taxes:
		if tax.charge_type == "Actual":
			tax.tax_amount = -as_decimal(tax.tax_amount)


def return_unreturned_rows(original, return_doc):
	"""Negate each row, limited to what earlier returns have not taken back of its original row."""
	# Imported here: inventory.returns imports this module.
	from frappe_books.inventory.returns import unreturned_quantities

	returned_rows = _submitted_returns(original)[1]
	left = unreturned_quantities(original, returned_rows)
	returned_serials = {
		serial for row in returned_rows for serial in parse_serial_numbers(row.get("serial_no"))
	}
	rows = []
	for row in return_doc.items:
		quantity = min(abs(as_decimal(row.stock_qty)), left[row.get(RETURN_LINK_FIELDS[original.doctype])])
		if quantity > 0:
			_negate_row(row, quantity, returned_serials)
			rows.append(row)
	return_doc.set("items", rows)


def _negate_row(row, quantity, returned_serials):
	row.stock_qty = -quantity
	row.qty = -quantity / as_decimal(row.conversion_factor or 1)
	serials = [serial for serial in parse_serial_numbers(row.serial_no) if serial not in returned_serials]
	row.serial_no = "\n".join(serials) or None


def set_quantity_signs(rows, is_return):
	"""A return takes quantities back, so its quantities are negative."""
	if not is_return:
		return
	for row in rows:
		for fieldname in ("stock_qty", "qty"):
			if row.get(fieldname):
				row.set(fieldname, -abs(flt(row.get(fieldname))))


def validate_quantity_signs(document):
	"""Only a return takes quantities back, so other documents refuse a negative quantity, as ERPNext does."""
	if document.get("return_against"):
		return
	if any(flt(row.qty) < 0 or flt(row.stock_qty) < 0 for row in document.items):
		frappe.throw(_("Quantity must be greater than zero."))


def validate_no_submitted_returns(doctype, name):
	"""An invoice with submitted returns cannot be cancelled before them."""
	names = frappe.get_all(doctype, filters={"return_against": name, "docstatus": 1}, pluck="name")
	if names:
		frappe.throw(
			_("Cancel the returns of {0} first: {1}.").format(name, ", ".join(names)), frappe.LinkExistsError
		)


def validate_return(invoice):
	original = frappe.get_doc(invoice.doctype, invoice.return_against, for_update=True)
	if original.docstatus != 1 or original.get("return_against"):
		frappe.throw(_("Returns can only reference a submitted original invoice."))
	if original.party != invoice.party:
		frappe.throw(_("A return must use the same party as the original invoice."))
	returns, returned_rows = _submitted_returns(original, exclude=invoice.name)
	_validate_returned_rows(original, returned_rows, invoice.items)
	_validate_returned_rates(invoice, original)
	_validate_value(invoice, original, returns, len(returned_rows))


def _validate_returned_rows(original, returned_rows, rows):
	"""A return takes back each item and batch, and serial number, as a transfer return does. The serial
	numbers are the original's, or those the transfers made from it picked."""
	# Imported here: inventory.returns imports this module.
	from frappe_books.inventory.invoice_transfer import transferred_rows
	from frappe_books.inventory.returns import (
		_validate_serial_numbers,
		validate_moved_quantities,
		validate_returned_row_quantities,
	)

	validate_moved_quantities(
		original, [*returned_rows, *rows], _("Returns of {0} exceed the quantity of {1} in {2}.")
	)
	validate_returned_row_quantities(original, returned_rows, rows)
	_validate_serial_numbers(original, returned_rows, rows, [*original.items, *transferred_rows(original)])


def _validate_returned_rates(invoice, original):
	"""A return credits each row at most at the rate, net of discount, its original row sold at, as ERPNext
	checks; a row without a link at most at the item's highest rate."""
	if bool(invoice.discount_after_tax) != bool(original.discount_after_tax):
		frappe.throw(_("A return must discount after tax when its original invoice does, and only then."))
	sold_rows = {row.name: _unit_value(original, row) for row in original.items}
	sold = {}
	for row in original.items:
		sold[row.item_code] = max(sold.get(row.item_code, 0), sold_rows[row.name])
	for row in invoice.items:
		limit = sold_rows.get(row.get(RETURN_LINK_FIELDS[invoice.doctype]), sold.get(row.item_code))
		if limit is None:
			continue
		# A rate is rounded per unit of its row, so another unit can differ by a smallest unit.
		tolerance = currency_unit(invoice.get("currency")) / as_decimal(row.conversion_factor or 1)
		if _unit_value(invoice, row) > limit + tolerance:
			frappe.throw(
				_("Row #{0}: {1} cannot be returned at more than it was sold for in {2}.").format(
					row.idx, row.item_code, original.name
				)
			)


def _unit_value(invoice, row):
	"""What a row charges per stock unit, net of its discount."""
	discount = as_decimal(row.discount_amount) if invoice.discount_after_tax else 0
	return (as_decimal(row.rate) - discount) / as_decimal(row.conversion_factor or 1)


def _validate_value(invoice, original, returns, returned_row_count):
	returned = sum_decimal(abs(as_decimal(row.grand_total)) for row in returns)
	returned += abs(as_decimal(invoice.grand_total))
	billed = abs(as_decimal(original.grand_total))
	# Each returned row is rounded on its own, which can add one smallest unit.
	tolerance = currency_unit(invoice.get("currency")) * (returned_row_count + len(invoice.items))
	if returned > billed + tolerance:
		frappe.throw(_("Returns against {0} cannot exceed its value of {1}.").format(original.name, billed))


def update_return_status(return_invoice, *, include_current):
	"""Keep the original invoice's return indicators consistent after submit or cancel."""
	original = frappe.get_doc(return_invoice.doctype, return_invoice.return_against)
	returned_rows = _submitted_returns(original, exclude=return_invoice.name)[1]
	if include_current:
		returned_rows += return_invoice.items
	returned_quantities = _item_quantities(returned_rows)
	original_quantities = _item_quantities(original.items)
	is_fully_returned = bool(original_quantities) and all(
		returned_quantities[item] >= quantity for item, quantity in original_quantities.items()
	)
	frappe.db.set_value(
		original.doctype, original.name, "is_fully_returned", int(is_fully_returned), update_modified=False
	)


def _submitted_returns(original, *, exclude=None):
	"""Return the other submitted returns and their item rows."""
	filters = {"return_against": original.name, "docstatus": 1}
	if exclude:
		filters["name"] = ["!=", exclude]
	returns = frappe.get_all(original.doctype, filters=filters, fields=["name", "grand_total"])
	if not returns:
		return [], []
	rows = frappe.get_all(
		original.meta.get_field("items").options,
		filters={
			"parenttype": original.doctype,
			"parentfield": "items",
			"parent": ["in", [row.name for row in returns]],
		},
		fields=["item_code", "batch_no", "stock_qty", "serial_no", RETURN_LINK_FIELDS[original.doctype]],
	)
	return returns, rows


def _item_quantities(rows):
	quantities = defaultdict(as_decimal)
	for row in rows:
		quantities[row.item_code] += abs(as_decimal(row.stock_qty))
	return quantities
