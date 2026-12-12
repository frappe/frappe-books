"""Stock transfer return rules and the original transfer's returned share."""

import frappe
from frappe import _
from frappe.utils import flt

from frappe_books.accounting.money import as_decimal
from frappe_books.inventory.serial_numbers import serial_numbers_in
from frappe_books.returns import (
	RETURN_LINK_FIELDS,
	locked_original,
	returned_rows,
	validate_return_party,
	validate_returned_rows,
)


def validate_transfer_return(transfer):
	"""Stop a return from taking back more than its original transfer moved, before it moved it, or for another party."""
	_validate_serial_numbers_exist(transfer)
	original = locked_original(transfer)
	validate_return_party(transfer, original)
	# A sales return is valued at its shipment's cost, which must not depend on the return.
	if transfer.posting_datetime() < original.posting_datetime():
		frappe.throw(_("A return cannot be dated before its original {0}.").format(original.name))
	returned = returned_rows(original, exclude=transfer.name, for_update=transfer.docstatus == 1)
	validate_returned_rows(original, returned, transfer.items)
	_validate_warehouses(original, transfer.items)


def _validate_serial_numbers_exist(transfer):
	"""A return takes back only serial numbers that still exist, as ERPNext links them: rows list them as text,
	which a rename did not change."""
	serial_numbers = serial_numbers_in(transfer.items)
	if not serial_numbers:
		return
	existing = frappe.get_all(
		"Books Serial No", filters={"name": ["in", sorted(serial_numbers)]}, pluck="name"
	)
	if missing := sorted(serial_numbers - set(existing)):
		frappe.throw(_("Serial number {0} does not exist.").format(", ".join(missing)))


def _validate_warehouses(original, rows):
	"""A return row linked to an original row moves its stock back through that row's warehouse."""
	link_field = RETURN_LINK_FIELDS[original.doctype]
	warehouses = {row.name: row.warehouse for row in original.items}
	for row in rows:
		warehouse = warehouses.get(row.get(link_field))
		if warehouse and row.warehouse != warehouse:
			frappe.throw(
				_("Row #{0}: A return of {1} must use warehouse {2}, as its original row does.").format(
					row.idx, row.item_code, warehouse
				)
			)


def update_returned_percent(transfer):
	"""Store on a return's original the share of its stock quantity that submitted returns take back."""
	if not transfer.return_against:
		return
	original = frappe.get_doc(transfer.doctype, transfer.return_against)
	moved = sum(abs(as_decimal(row.stock_qty)) for row in original.items)
	returned = sum(abs(as_decimal(row.stock_qty)) for row in returned_rows(original, for_update=True))
	per_returned = flt(returned / moved * 100, 2) if moved else 0
	frappe.db.set_value(
		original.doctype, original.name, "per_returned", min(per_returned, 100), update_modified=False
	)
