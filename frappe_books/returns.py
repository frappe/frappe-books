"""Returns: credit notes, debit notes and return transfers, which take back at most what their original has left."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.model.mapper import get_mapped_doc
from frappe.utils import flt

from frappe_books.accounting.money import as_decimal
from frappe_books.inventory.serial_numbers import (
	format_serial_numbers,
	parse_serial_numbers,
	serial_numbers_in,
)
from frappe_books.inventory.stock import (
	batch_quantities,
	format_quantity,
	remaining_quantities,
	validate_moved_quantities,
)
from frappe_books.inventory.units import validate_source_unit
from frappe_books.settings import require_feature

# The row field that links a return row to the original row it takes back, as ERPNext names it.
RETURN_LINK_FIELDS = {
	"Books Sales Invoice": "sales_invoice_item",
	"Books Purchase Invoice": "purchase_invoice_item",
	"Books Delivery Note": "dn_detail",
	"Books Purchase Receipt": "purchase_receipt_item",
}
# The original's fields a return does not copy, besides its posting date and time.
UNMAPPED_FIELDS = {
	"Books Sales Invoice": ["coupon_code", "make_auto_payment", "redeem_loyalty_points", "loyalty_points"],
	"Books Purchase Invoice": ["make_auto_payment"],
	"Books Delivery Note": [],
	"Books Purchase Receipt": [],
}


def map_return(doctype, name):
	"""Return an unsaved return of what an original has left to take back."""
	require_feature("enable_invoice_returns")
	return get_mapped_doc(doctype, name, _return_mapping(doctype), postprocess=_prepare_return)


def _return_mapping(doctype):
	meta = frappe.get_meta(doctype)
	item_doctype = meta.get_field("items").options
	mapping = {
		doctype: {
			"doctype": doctype,
			"validation": {"docstatus": ["=", 1]},
			"field_map": {"name": "return_against"},
			"field_no_map": ["posting_date", "posting_time", *UNMAPPED_FIELDS[doctype]],
		},
		item_doctype: {"doctype": item_doctype, "field_map": {"name": RETURN_LINK_FIELDS[doctype]}},
	}
	if meta.has_field("taxes"):
		tax_doctype = meta.get_field("taxes").options
		mapping[tax_doctype] = {"doctype": tax_doctype}
	return mapping


def _prepare_return(original, return_doc):
	if original.return_against:
		frappe.throw(_("Create a return from the original {0}.").format(_(original.doctype)))
	return_unreturned_rows(original, return_doc)
	if not return_doc.items:
		frappe.throw(_("{0} is already fully returned.").format(original.name))
	if return_doc.get("taxes"):
		_give_back_actual_charges(original, return_doc.taxes)
	return_doc.calculate()


def _give_back_actual_charges(original, taxes):
	"""A return gives back what earlier returns left of its original's Actual charges, as ERPNext maps them."""
	left = unreturned_charges(original)
	for tax in taxes:
		if tax.charge_type != "Actual":
			continue
		key = charge_key(tax)
		amount = min(abs(as_decimal(tax.tax_amount)), max(left[key], 0))
		left[key] -= amount
		_account, is_charge = key
		tax.tax_amount = -amount if is_charge else amount


def unreturned_charges(original, exclude=None, for_update=False):
	"""Map each account and side of the original's Actual charges to what submitted returns, but the
	excluded one, have not given back."""
	left = defaultdict(as_decimal)
	for tax in original.taxes:
		if tax.charge_type == "Actual":
			left[charge_key(tax)] += abs(as_decimal(tax.tax_amount))
	for tax in _returned_charges(original, exclude, for_update):
		left[charge_key(tax, given_back=True)] -= abs(as_decimal(tax.tax_amount))
	return left


def charge_key(tax, given_back=False):
	"""The account and side of an Actual charge, or of the original charge a return's row gives back."""
	return tax.account_head, (as_decimal(tax.tax_amount) > 0) != given_back


def _returned_charges(original, exclude, for_update):
	"""The Actual tax rows of the submitted returns against an original, but the excluded one."""
	names = _return_names(original, exclude, for_update)
	if not names:
		return []
	return frappe.db.get_values(
		original.meta.get_field("taxes").options,
		{
			"parenttype": original.doctype,
			"parentfield": "taxes",
			"parent": ["in", names],
			"charge_type": "Actual",
		},
		["account_head", "tax_amount"],
		as_dict=True,
		for_update=for_update,
	)


def return_unreturned_rows(original, return_doc):
	"""Negate each row, limited to what earlier returns have not taken back of its original row."""
	returned = returned_rows(original)
	left = unreturned_quantities(original, returned)
	returned_serials = serial_numbers_in(returned)
	rows = []
	for row in return_doc.items:
		quantity = min(abs(as_decimal(row.stock_qty)), left[row.get(RETURN_LINK_FIELDS[original.doctype])])
		if quantity > 0:
			_negate_row(row, quantity, returned_serials)
			rows.append(row)
	return_doc.set("items", rows)


def _negate_row(row, quantity, returned_serials):
	row.stock_qty = -quantity
	row.qty = None  # populate_units derives it from the stock quantity
	serials = [serial for serial in parse_serial_numbers(row.serial_no) if serial not in returned_serials]
	row.serial_no = format_serial_numbers(serials)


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


def locked_original(return_doc):
	"""Lock and return a return's original, which must be submitted and not a return itself."""
	original = frappe.get_doc(return_doc.doctype, return_doc.return_against, for_update=True)
	if original.docstatus != 1 or original.get("return_against"):
		frappe.throw(_("A return must reference a submitted original {0}.").format(_(return_doc.doctype)))
	return original


def validate_return_party(return_doc, original):
	"""A return goes back to the party of its original, as ERPNext checks."""
	if return_doc.party != original.party:
		frappe.throw(_("A return must use the same party as its original {0}.").format(original.name))


def validate_returned_rows(original, returned, rows, moved_rows=None):
	"""The rows take back, with the `returned` rows of earlier returns, at most what the original moved of each
	item and batch and what each of its rows has left, and only serial numbers it, or `moved_rows`, moved."""
	validate_moved_quantities(
		original, [*returned, *rows], _("Returns of {0} exceed the quantity of {1} in {2}.")
	)
	_validate_row_quantities(original, returned, rows)
	validate_returned_serial_numbers(original, returned, rows, moved_rows)


def _validate_row_quantities(original, returned, rows):
	"""A return row linked to an original row has its item and unit and takes back at most what it has left,
	as ERPNext checks."""
	link_field = RETURN_LINK_FIELDS[original.doctype]
	original_rows = {row.name: row for row in original.items}
	left = unreturned_quantities(original, returned)
	for row in rows:
		link = row.get(link_field)
		if not link:
			continue
		original_row = original_rows.get(link)
		_validate_linked_row(row, original_row, original.name)
		validate_source_unit(row, original_row, original.name)
		quantity = abs(as_decimal(row.stock_qty))
		if quantity > left[link]:
			frappe.throw(
				_("Row #{0}: Cannot return more than {1} of {2}.").format(
					row.idx, format_quantity(max(left[link], 0)), row.item_code
				)
			)
		left[link] -= quantity


def _validate_linked_row(row, linked, original_name):
	"""A return row takes back its original row's item, batch and serial numbers, as that row's rate values
	it."""
	if not linked or linked.item_code != row.item_code:
		frappe.throw(_("Row #{0}: {1} is not in {2}.").format(row.idx, row.item_code, original_name))
	if (linked.batch_no or "") != (row.batch_no or ""):
		frappe.throw(
			_("Row #{0}: The batch must be that of the row of {1} it returns.").format(row.idx, original_name)
		)
	listed = parse_serial_numbers(linked.serial_no)
	unlisted = [serial for serial in parse_serial_numbers(row.serial_no) if serial not in listed]
	# An original row may leave its serial numbers to its transfer, which picks them.
	if listed and unlisted:
		frappe.throw(
			_("Serial number {0} is not in the row of {1} it returns.").format(unlisted[0], original_name)
		)


def validate_returned_serial_numbers(original, returned, rows, moved_rows=None):
	"""The rows return only serial numbers the original's rows, or `moved_rows`, moved and none returned."""
	moved = _serial_numbers(original.items if moved_rows is None else moved_rows)
	already_returned = _serial_numbers(returned)
	for item, serial_number in sorted(_serial_numbers(rows)):
		if (item, serial_number) not in moved:
			frappe.throw(_("Serial number {0} is not in {1}.").format(serial_number, original.name))
		if (item, serial_number) in already_returned:
			frappe.throw(_("Serial number {0} is already returned.").format(serial_number))


def unreturned_quantities(original, returned):
	"""Map each original row to the stock quantity the `returned` rows have not taken back."""
	left = {row.name: abs(as_decimal(row.stock_qty)) for row in original.items}
	return untaken_quantities(original.items, left, returned, RETURN_LINK_FIELDS[original.doctype])


def untaken_quantities(rows, left, taken, link_field):
	"""Map each row to its quantity in `left` less what the `taken` rows linked to it by `link_field` took.

	A taken row without a link, from before rows were linked, takes from its item's and batch's rows in order.
	"""
	left = dict(left)
	unlinked = []
	for row in taken:
		if row.get(link_field) in left:
			left[row.get(link_field)] -= abs(as_decimal(row.stock_qty))
		else:
			unlinked.append(row)
	unlinked_quantities = batch_quantities(unlinked)
	for row in rows:
		key = (row.item_code, row.batch_no or "")
		quantity = min(max(left[row.name], 0), unlinked_quantities[key])
		left[row.name] -= quantity
		unlinked_quantities[key] -= quantity
	return left


def kept_quantities(original, *, for_update=False):
	"""Return what the original moved less what its returns took back, per item and batch."""
	return remaining_quantities(
		batch_quantities(original.items), returned_rows(original, for_update=for_update)
	)


def returned_rows(original, exclude=None, *, for_update=False):
	"""Return the item rows of the submitted returns against an original, but the excluded one.

	A posting reads them `for_update`, under its lock on the original: a locking read sees the returns committed
	after this request's first read, which a plain read does not.
	"""
	names = _return_names(original, exclude, for_update)
	if not names:
		return []
	return frappe.db.get_values(
		original.meta.get_field("items").options,
		{"parenttype": original.doctype, "parentfield": "items", "parent": ["in", names]},
		["item_code", "batch_no", "stock_qty", "serial_no", RETURN_LINK_FIELDS[original.doctype]],
		as_dict=True,
		order_by=None,
		for_update=for_update,
	)


def _return_names(original, exclude=None, for_update=False):
	filters = {"return_against": original.name, "docstatus": 1}
	if exclude:
		filters["name"] = ["!=", exclude]
	return frappe.db.get_values(
		original.doctype, filters, "name", pluck=True, order_by=None, for_update=for_update
	)


def _serial_numbers(rows):
	return {
		(row.get("item_code"), serial_number)
		for row in rows
		for serial_number in parse_serial_numbers(row.get("serial_no"))
	}
