"""Stock transfer return rules and the original transfer's returned share."""

import frappe
from frappe import _
from frappe.utils import flt

from frappe_books.accounting.money import as_decimal
from frappe_books.returns import locked_original, returned_rows, validate_returned_rows


def validate_transfer_return(transfer):
	"""Stop a return from taking back more than its original transfer moved, or before it moved it."""
	original = locked_original(transfer)
	# A sales return is valued at its shipment's cost, which must not depend on the return.
	if transfer.posting_datetime() < original.posting_datetime():
		frappe.throw(_("A return cannot be dated before its original {0}.").format(original.name))
	returned = returned_rows(original, exclude=transfer.name, for_update=transfer.docstatus == 1)
	validate_returned_rows(original, returned, transfer.items)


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
