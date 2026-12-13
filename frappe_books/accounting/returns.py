"""Invoice return validation and the original invoice's return status."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.model.mapper import get_mapped_doc
from frappe.utils import flt

from frappe_books.accounting.money import as_decimal, currency_unit, rounded, sum_decimal
from frappe_books.inventory.stock import parse_serial_numbers
from frappe_books.settings import require_feature

# The row field that links a return row to the original row it takes back.
RETURN_ROW_FIELD = "return_against_row"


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
			item_doctype: {"doctype": item_doctype, "field_map": {"name": RETURN_ROW_FIELD}},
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
	"""Negate each row, limited to what earlier returns have not taken back of its original row."""
	# Imported here: inventory.returns imports this module.
	from frappe_books.inventory.returns import unreturned_quantities

	returned_rows = _submitted_returns(original)[1]
	left = unreturned_quantities(original, returned_rows)
	returned_serials = {serial for row in returned_rows for serial in parse_serial_numbers(row.serial_number)}
	rows = []
	for row in return_doc.items:
		quantity = min(abs(as_decimal(row.quantity)), left[row.get(RETURN_ROW_FIELD)])
		if quantity > 0:
			_negate_row(row, quantity, returned_serials)
			rows.append(row)
	return_doc.set("items", rows)


def _negate_row(row, quantity, returned_serials):
	row.quantity = -quantity
	row.transfer_quantity = None  # populate_units derives it from the quantity
	serials = [serial for serial in parse_serial_numbers(row.serial_number) if serial not in returned_serials]
	row.serial_number = "\n".join(serials) or None


def original_rows(document) -> tuple[str | None, dict]:
	"""Return the row field that links a return's rows to its original's, and the original's rows by name."""
	if not document.get("return_against"):
		return None, {}
	rows = frappe.get_all(
		document.meta.get_field("items").options,
		filters={"parenttype": document.doctype, "parent": document.return_against},
		fields=["name", "item", "transfer_unit", "unit_conversion_factor"],
	)
	return RETURN_ROW_FIELD, {row.name: row for row in rows}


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
	"""A return takes quantities back, so its quantities are negative."""
	if not is_return:
		return
	for row in rows:
		for fieldname in ("quantity", "transfer_quantity"):
			if row.get(fieldname):
				row.set(fieldname, -abs(flt(row.get(fieldname))))


def validate_quantity_signs(document):
	"""Only a return takes quantities back, so other documents refuse a negative quantity, as ERPNext does."""
	if document.get("return_against"):
		return
	if any(flt(row.quantity) < 0 or flt(row.transfer_quantity) < 0 for row in document.items):
		frappe.throw(_("Quantity must be greater than zero."))


def validate_no_submitted_returns(doctype, name, *, for_update=False):
	"""A document with submitted returns cannot be cancelled before them. A cancel reads them `for_update`, to
	see a return submitted while it waited for the document's lock."""
	names = frappe.db.get_values(
		doctype,
		{"return_against": name, "docstatus": 1},
		"name",
		pluck=True,
		order_by=None,
		for_update=for_update,
	)
	if names:
		frappe.throw(
			_("Cancel the returns of {0} first: {1}.").format(name, ", ".join(names)), frappe.LinkExistsError
		)


def validate_return(invoice):
	original = frappe.get_doc(invoice.doctype, invoice.return_against, for_update=True)
	if original.docstatus != 1 or original.get("return_against"):
		frappe.throw(_("Returns can only reference a submitted original invoice."))
	validate_return_party(invoice, original)
	returns, returned_rows = _submitted_returns(
		original, exclude=invoice.name, for_update=invoice.docstatus == 1
	)
	_validate_returned_rows(original, returned_rows, invoice.items)
	_validate_returned_rates(invoice, original)
	_validate_value(invoice, original, returns, len(returned_rows))


def validate_return_party(return_doc, original):
	"""A return goes back to the party of its original, as ERPNext checks."""
	if return_doc.party != original.party:
		frappe.throw(_("A return must use the same party as its original {0}.").format(original.name))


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
	"""A return credits each row at most at what its original row sold for per stock unit, net of discount
	and with tax, as ERPNext caps a returned rate; a row without a link at most at the item's highest."""
	sold_rows = {row.name: _unit_value(original, row) for row in original.items}
	sold = {}
	for row in original.items:
		sold[row.item] = max(sold.get(row.item, 0), sold_rows[row.name])
	for row in invoice.items:
		limit = sold_rows.get(row.get(RETURN_ROW_FIELD), sold.get(row.item))
		if limit is not None and _unit_value(invoice, row) > limit + _unit_rounding(invoice, row):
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
	"""Give each fixed row discount of a return its share of its original row's, by quantity; a row
	without a link its share of its item's and batch's."""
	per_row = _fixed_discounts_per_unit(original.items, lambda row: row.name)
	per_item = _fixed_discounts_per_unit(original.items, lambda row: (row.item, row.batch))
	for row in credit_note.items:
		if row.set_item_discount_amount:
			unit_discount = per_row.get(row.get(RETURN_ROW_FIELD), per_item[row.item, row.batch])
			share = unit_discount * abs(as_decimal(row.quantity))
			row.item_discount_amount = rounded(share, credit_note.get("currency"))


def _fixed_discounts_per_unit(rows, key):
	discounts = defaultdict(as_decimal)
	quantities = defaultdict(as_decimal)
	for row in rows:
		if row.set_item_discount_amount:
			discounts[key(row)] += as_decimal(row.item_discount_amount)
			quantities[key(row)] += abs(as_decimal(row.quantity))
	return defaultdict(as_decimal, {group: discounts[group] / quantities[group] for group in discounts})


def update_return_status(return_invoice, *, include_current):
	"""Keep the original invoice's return indicators consistent after submit or cancel."""
	original = frappe.get_doc(return_invoice.doctype, return_invoice.return_against)
	returned_rows = _submitted_returns(original, exclude=return_invoice.name, for_update=True)[1]
	if include_current:
		returned_rows += return_invoice.items
	is_returned = any(_item_quantities(returned_rows).values())
	is_fully_returned = returns_all(original, returned_rows)
	frappe.db.set_value(
		original.doctype,
		original.name,
		{"is_returned": int(is_returned), "is_fully_returned": int(is_fully_returned)},
		update_modified=False,
	)


def returns_all(original, rows):
	"""Whether the return `rows` take back all of each item the original billed."""
	returned_quantities = _item_quantities(rows)
	original_quantities = _item_quantities(original.items)
	return bool(original_quantities) and all(
		returned_quantities[item] >= quantity for item, quantity in original_quantities.items()
	)


def returned_rows(original, exclude=None, for_update=False):
	"""Return the item rows of the submitted returns against an original, but the excluded one."""
	return _submitted_returns(original, exclude=exclude, for_update=for_update)[1]


def _submitted_returns(original, *, exclude=None, for_update=False):
	"""Return the other submitted returns and their item rows.

	A posting reads them `for_update`, under its lock on the original: a locking read sees the returns committed
	after this request's first read, which a plain read does not.
	"""
	filters = {"return_against": original.name, "docstatus": 1}
	if exclude:
		filters["name"] = ["!=", exclude]
	returns = frappe.db.get_values(
		original.doctype,
		filters,
		["name", "grand_total"],
		as_dict=True,
		order_by=None,
		for_update=for_update,
	)
	if not returns:
		return [], []
	rows = frappe.db.get_values(
		original.meta.get_field("items").options,
		{
			"parenttype": original.doctype,
			"parentfield": "items",
			"parent": ["in", [row.name for row in returns]],
		},
		["item", "batch", "quantity", "serial_number", RETURN_ROW_FIELD],
		as_dict=True,
		order_by=None,
		for_update=for_update,
	)
	return returns, rows


def _item_quantities(rows):
	quantities = defaultdict(as_decimal)
	for row in rows:
		quantities[row.item] += abs(as_decimal(row.quantity))
	return quantities
