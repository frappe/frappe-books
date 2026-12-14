from collections import defaultdict

import frappe
from frappe import _
from frappe.model.mapper import get_mapped_doc
from frappe.utils import get_datetime

from frappe_books.accounting.money import as_decimal
from frappe_books.accounting.returns import RETURN_ROW_FIELD, return_unreturned_rows, validate_return_party
from frappe_books.inventory.stock import format_quantity, net_rate, parse_serial_numbers
from frappe_books.inventory.units import validate_source_unit
from frappe_books.settings import require_feature


def map_transfer_return(doctype, name):
	"""Return an unsaved return of what a transfer moved and earlier returns have not taken back."""
	require_feature("enable_invoice_returns")
	item_doctype = frappe.get_meta(doctype).get_field("items").options
	return get_mapped_doc(
		doctype,
		name,
		{
			doctype: {
				"doctype": doctype,
				"validation": {"docstatus": ["=", 1]},
				"field_map": {"name": "return_against"},
				# A return does not move stock for the original's invoice.
				"field_no_map": ["date", "back_reference", "is_returned"],
			},
			item_doctype: {"doctype": item_doctype, "field_map": {"name": RETURN_ROW_FIELD}},
		},
		postprocess=_prepare_return,
	)


def _prepare_return(transfer, return_transfer):
	if transfer.return_against:
		frappe.throw(_("Create a return from the original {0}.").format(_(transfer.doctype)))
	_take_net_rates(return_transfer.items)
	return_unreturned_rows(transfer, return_transfer)
	if not return_transfer.items:
		frappe.throw(_("{0} is already fully returned.").format(transfer.name))
	return_transfer.calculate()


def _take_net_rates(rows):
	"""A return takes stock back at its original's value, so its rows take their original's rates net of
	their discounts, which any part of a row keeps."""
	for row in rows:
		row.rate = net_rate(row)
		row.item_discount_percent = row.item_discount_amount = 0


def validate_transfer_return(transfer):
	"""Stop a return from taking back more than its original transfer moved, before it moved it, or for another
	party."""
	_validate_serial_numbers_exist(transfer)
	original = frappe.get_doc(transfer.doctype, transfer.return_against, for_update=True)
	if original.docstatus != 1 or original.return_against:
		frappe.throw(_("A return must reference a submitted original {0}.").format(_(transfer.doctype)))
	validate_return_party(transfer, original)
	# A sales return is valued at its shipment's cost, which must not depend on the return.
	if get_datetime(transfer.date) < get_datetime(original.date):
		frappe.throw(_("A return cannot be dated before its original {0}.").format(original.name))
	returned = returned_rows(original, exclude=transfer.name, for_update=transfer.docstatus == 1)
	validate_moved_quantities(
		original, [*returned, *transfer.items], _("Returns of {0} exceed the quantity of {1} in {2}.")
	)
	validate_returned_row_quantities(original, returned, transfer.items)
	_validate_serial_numbers(original, returned, transfer.items)
	_validate_locations(original, transfer.items)


def _validate_serial_numbers_exist(transfer):
	"""A return takes back only serial numbers that still exist, as ERPNext links them: rows list them as text,
	which a rename did not change."""
	serial_numbers = {serial for row in transfer.items for serial in parse_serial_numbers(row.serial_number)}
	if not serial_numbers:
		return
	existing = frappe.get_all(
		"Books Serial Number", filters={"name": ["in", sorted(serial_numbers)]}, pluck="name"
	)
	if missing := sorted(serial_numbers - set(existing)):
		frappe.throw(_("Serial number {0} does not exist.").format(", ".join(missing)))


def _validate_locations(original, rows):
	"""A return row linked to an original row moves its stock back through that row's location."""
	locations = {row.name: row.location for row in original.items}
	for row in rows:
		location = locations.get(row.get(RETURN_ROW_FIELD))
		if location and row.location != location:
			frappe.throw(
				_("Row #{0}: A return of {1} must use location {2}, as its original row does.").format(
					row.idx, row.item, location
				)
			)


def returned_rows(original, exclude=None, *, for_update=False):
	"""Return the item rows of the submitted returns against a transfer, but the excluded one.

	A posting reads them `for_update`, under its lock on the original: a locking read sees the returns committed
	after this request's first read, which a plain read does not.
	"""
	filters = {"return_against": original.name, "docstatus": 1}
	if exclude:
		filters["name"] = ["!=", exclude]
	names = frappe.db.get_values(
		original.doctype, filters, "name", pluck=True, order_by=None, for_update=for_update
	)
	if not names:
		return []
	return frappe.db.get_values(
		original.meta.get_field("items").options,
		{"parenttype": original.doctype, "parent": ["in", names]},
		["item", "batch", "quantity", "serial_number", RETURN_ROW_FIELD],
		as_dict=True,
		order_by=None,
		for_update=for_update,
	)


def validate_moved_quantities(transfer, rows, message, moved=None):
	"""Throw `message` when the rows hold more of an item and batch than the transfer moved, or `moved`."""
	if moved is None:
		moved = batch_quantities(transfer.items)
	for (item, batch), quantity in batch_quantities(rows).items():
		if quantity > moved[(item, batch)]:
			label = f"{item} ({batch})" if batch else item
			frappe.throw(message.format(label, format_quantity(moved[(item, batch)]), transfer.name))


def validate_returned_row_quantities(original, returned_rows, rows):
	"""A return row linked to an original row has its item and unit and takes back at most what it has left,
	as ERPNext checks."""
	original_rows = {row.name: row for row in original.items}
	left = unreturned_quantities(original, returned_rows)
	for row in rows:
		link = row.get(RETURN_ROW_FIELD)
		if not link:
			continue
		original_row = original_rows.get(link)
		_validate_linked_row(row, original_row, original.name)
		validate_source_unit(row, original_row, original.name)
		quantity = abs(as_decimal(row.quantity))
		if quantity > left[link]:
			frappe.throw(
				_("Row #{0}: Cannot return more than {1} of {2}.").format(
					row.idx, format_quantity(max(left[link], 0)), row.item
				)
			)
		left[link] -= quantity


def _validate_linked_row(row, linked, original_name):
	"""A return row takes back its original row's item, batch and serial numbers, as that row's rate values
	it."""
	if not linked or linked.item != row.item:
		frappe.throw(_("Row #{0}: {1} is not in {2}.").format(row.idx, row.item, original_name))
	if (linked.batch or "") != (row.batch or ""):
		frappe.throw(
			_("Row #{0}: The batch must be that of the row of {1} it returns.").format(row.idx, original_name)
		)
	listed = parse_serial_numbers(linked.serial_number)
	unlisted = [serial for serial in parse_serial_numbers(row.serial_number) if serial not in listed]
	# An original row may leave its serial numbers to its transfer, which picks them.
	if listed and unlisted:
		frappe.throw(
			_("Serial number {0} is not in the row of {1} it returns.").format(unlisted[0], original_name)
		)


def unreturned_quantities(original, returned_rows):
	"""Map each original row to the quantity returns have not taken back.

	A returned row without a link, from before returns linked their rows, takes from its item's and
	batch's rows in order.
	"""
	left = {row.name: abs(as_decimal(row.quantity)) for row in original.items}
	unlinked = []
	for row in returned_rows:
		if row.get(RETURN_ROW_FIELD) in left:
			left[row.get(RETURN_ROW_FIELD)] -= abs(as_decimal(row.quantity))
		else:
			unlinked.append(row)
	unlinked_quantities = batch_quantities(unlinked)
	for row in original.items:
		key = (row.item, row.batch or "")
		taken = min(max(left[row.name], 0), unlinked_quantities[key])
		left[row.name] -= taken
		unlinked_quantities[key] -= taken
	return left


def _validate_serial_numbers(original, returned, rows, moved_rows=None):
	"""The rows return only serial numbers the original's rows, or `moved_rows`, moved and none returned."""
	moved = _serial_numbers(original.items if moved_rows is None else moved_rows)
	already_returned = _serial_numbers(returned)
	for item, serial_number in sorted(_serial_numbers(rows)):
		if (item, serial_number) not in moved:
			frappe.throw(_("Serial number {0} is not in {1}.").format(serial_number, original.name))
		if (item, serial_number) in already_returned:
			frappe.throw(_("Serial number {0} is already returned.").format(serial_number))


def batch_quantities(rows):
	quantities = defaultdict(as_decimal)
	for row in rows:
		quantities[(row.item, row.batch or "")] += abs(as_decimal(row.quantity))
	return quantities


def remaining_quantities(quantities, taken_rows):
	"""Return the quantities by item and batch, less the taken rows' quantities."""
	remaining = defaultdict(as_decimal, quantities)
	for key, quantity in batch_quantities(taken_rows).items():
		remaining[key] -= quantity
	return remaining


def _serial_numbers(rows):
	return {
		(row.item, serial_number) for row in rows for serial_number in parse_serial_numbers(row.serial_number)
	}
