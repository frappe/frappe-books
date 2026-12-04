"""Invoice return validation and the original invoice's return status."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.model.mapper import get_mapped_doc
from frappe.utils import flt

from frappe_books.accounting.money import as_decimal, currency_unit, rounded, sum_decimal
from frappe_books.inventory.stock import parse_serial_numbers
from frappe_books.settings import require_feature


def map_return(invoice_doctype, invoice_name):
	"""Return an unsaved credit note or purchase return for the whole invoice."""
	require_feature("enable_invoice_returns")
	item_doctype = frappe.get_meta(invoice_doctype).get_field("items").options
	return get_mapped_doc(
		invoice_doctype,
		invoice_name,
		{
			invoice_doctype: {
				"doctype": invoice_doctype,
				"validation": {"docstatus": ["=", 1]},
				"field_map": {"name": "return_against"},
				"field_no_map": [
					"date",
					"quote",
					"make_auto_payment",
					"redeem_loyalty_points",
					"loyalty_points",
				],
			},
			item_doctype: {"doctype": item_doctype},
			"Books Applied Coupon Codes": {"doctype": "Books Applied Coupon Codes", "ignore": True},
		},
		postprocess=_prepare_return,
	)


def _prepare_return(invoice, credit_note):
	if invoice.return_against:
		frappe.throw(_("Create a return from the original invoice."))
	if invoice.is_fully_returned:
		frappe.throw(_("This invoice is already fully returned."))
	return_unreturned_rows(invoice, credit_note)
	credit_note.calculate()


def return_unreturned_rows(original, return_doc):
	"""Negate each row, limited to what earlier returns have not taken back."""
	# Imported here: inventory.returns imports this module.
	from frappe_books.inventory.returns import batch_quantities, remaining_quantities

	returned_rows = _submitted_returns(original)[1]
	remaining = remaining_quantities(batch_quantities(original.items), returned_rows)
	returned_serials = {serial for row in returned_rows for serial in parse_serial_numbers(row.serial_number)}
	rows = []
	for row in return_doc.items:
		key = (row.item, row.batch or "")
		quantity = min(abs(as_decimal(row.quantity)), remaining[key])
		remaining[key] -= quantity
		if quantity > 0:
			_negate_row(row, quantity, returned_serials)
			rows.append(row)
	return_doc.set("items", rows)


def _negate_row(row, quantity, returned_serials):
	row.quantity = -quantity
	row.transfer_quantity = -quantity / as_decimal(row.unit_conversion_factor or 1)
	serials = [serial for serial in parse_serial_numbers(row.serial_number) if serial not in returned_serials]
	row.serial_number = "\n".join(serials) or None


def sold_rates(return_doc):
	"""Map item to the rate per stock unit the original invoice sold it at, the highest where it sold at several."""
	item_doctype = return_doc.meta.get_field("items").options
	rows = frappe.get_all(
		item_doctype,
		filters={"parent": return_doc.return_against, "parenttype": return_doc.doctype},
		fields=["item", "rate"],
	)
	rates = {}
	for row in rows:
		rates[row.item] = max(rates.get(row.item, 0), as_decimal(row.rate))
	return rates


def set_quantity_signs(rows, is_return):
	"""A return takes quantities back, so its quantities are negative, and every other document's positive."""
	sign = -1 if is_return else 1
	for row in rows:
		for fieldname in ("quantity", "transfer_quantity"):
			if row.get(fieldname):
				row.set(fieldname, sign * abs(flt(row.get(fieldname))))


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
	from frappe_books.inventory.returns import _validate_serial_numbers, validate_moved_quantities

	validate_moved_quantities(
		original, [*returned_rows, *rows], _("Returns of {0} exceed the quantity of {1} in {2}.")
	)
	_validate_serial_numbers(original, returned_rows, rows, [*original.items, *transferred_rows(original)])


def _validate_returned_rates(invoice, original):
	"""A return credits each item at most at what it was sold for per stock unit, net of discount and with
	tax, as ERPNext caps a returned rate."""
	sold = {}
	for row in original.items:
		sold[row.item] = max(sold.get(row.item, 0), _unit_value(original, row))
	for row in invoice.items:
		if row.item in sold and _unit_value(invoice, row) > sold[row.item] + _unit_rounding(invoice, row):
			frappe.throw(
				_("Row #{0}: {1} cannot be returned at more than it was sold for in {2}.").format(
					row.idx, row.item, original.name
				)
			)


def _unit_value(invoice, row):
	"""What a row charges per stock unit, net of its discount and with its tax."""
	total = row.item_discounted_total if invoice.discount_after_tax else row.item_taxed_total
	return abs(as_decimal(total) / as_decimal(row.quantity))


def _unit_rounding(invoice, row):
	"""A row rounds its amount, discount and each tax, so a unit of another row can differ by that many
	smallest units, and a row of less than a unit by that many shared over its quantity: a few grams of an
	item kept in kilograms differ by much more per kilogram."""
	taxes = frappe.get_cached_doc("Books Tax", row.tax).details if row.tax else []
	units = min(abs(as_decimal(row.quantity)), 1)
	return currency_unit(invoice.get("currency")) * (2 + len(taxes)) / units


def _validate_value(invoice, original, returns, returned_row_count):
	returned = sum_decimal(abs(as_decimal(row.grand_total)) for row in returns)
	returned += abs(as_decimal(invoice.grand_total))
	billed = abs(as_decimal(original.grand_total))
	# Each returned row is rounded on its own, which can add one smallest unit.
	tolerance = currency_unit(invoice.get("currency")) * (returned_row_count + len(invoice.items))
	if returned > billed + tolerance:
		frappe.throw(_("Returns against {0} cannot exceed its value of {1}.").format(original.name, billed))


def share_fixed_row_discounts(credit_note, original):
	"""Give each fixed row discount of a return its share of the original's, by quantity."""
	per_unit = _fixed_discounts_per_unit(original.items)
	for row in credit_note.items:
		if row.set_item_discount_amount:
			share = per_unit[row.item, row.batch] * abs(as_decimal(row.quantity))
			row.item_discount_amount = rounded(share, credit_note.get("currency"))


def _fixed_discounts_per_unit(rows):
	discounts = defaultdict(as_decimal)
	quantities = defaultdict(as_decimal)
	for row in rows:
		if row.set_item_discount_amount:
			discounts[row.item, row.batch] += as_decimal(row.item_discount_amount)
			quantities[row.item, row.batch] += abs(as_decimal(row.quantity))
	return defaultdict(as_decimal, {key: discounts[key] / quantities[key] for key in discounts})


def update_return_status(return_invoice, *, include_current):
	"""Keep the original invoice's return indicators consistent after submit or cancel."""
	original = frappe.get_doc(return_invoice.doctype, return_invoice.return_against)
	returned_rows = _submitted_returns(original, exclude=return_invoice.name)[1]
	if include_current:
		returned_rows += return_invoice.items
	returned_quantities = _item_quantities(returned_rows)
	original_quantities = _item_quantities(original.items)
	is_returned = any(returned_quantities.values())
	is_fully_returned = bool(original_quantities) and all(
		returned_quantities[item] >= quantity for item, quantity in original_quantities.items()
	)
	frappe.db.set_value(
		original.doctype,
		original.name,
		{"is_returned": int(is_returned), "is_fully_returned": int(is_fully_returned)},
		update_modified=False,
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
		fields=["item", "batch", "quantity", "serial_number"],
	)
	return returns, rows


def _item_quantities(rows):
	quantities = defaultdict(as_decimal)
	for row in rows:
		quantities[row.item] += abs(as_decimal(row.quantity))
	return quantities
