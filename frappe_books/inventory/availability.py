from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import flt, now_datetime

from frappe_books.accounting.money import as_decimal
from frappe_books.dates import posting_datetime
from frappe_books.inventory.invoice_transfer import default_location
from frappe_books.inventory.stock import insufficient_stock_message
from frappe_books.inventory.stock_levels import available_quantities, stock_levels

INVOICE_DOCTYPES = ("Books Sales Invoice", "Books Purchase Invoice")


@frappe.whitelist()
def get_stock_location(doctype: str, is_pos: bool = False) -> str | None:
	"""Return where an invoice of the doctype moves its stock, as its stock transfer would."""
	# A quote ships like the sales invoice made from it.
	invoice_doctype = "Books Sales Invoice" if doctype == "Books Quotation" else doctype
	if invoice_doctype not in INVOICE_DOCTYPES:
		frappe.throw(_("Only invoices move stock from a default location."))
	frappe.has_permission(doctype, "read", throw=True)
	return default_location(frappe.new_doc(invoice_doctype, is_pos=is_pos))


@frappe.whitelist()
def get_stock_quantities(location: str | None = None, items: list[str] | None = None) -> list[dict]:
	"""Return the stock of each item, or of the `items`, and of each batch, that the user may read, at the
	location when given."""
	# Unrounded: the POS sums the batches into the item's stock.
	return [
		{"item_code": item, "batch_no": batch or None, "actual_qty": flt(quantity)}
		for (item, batch), quantity in stock_levels(items, location, as_user=True).items()
	]


def stock_shortfalls(invoice, groups=None, as_user=False) -> list[dict]:
	"""Return each item, and batch, that the invoice's rows together need more of than where it ships from
	holds, as its transfer would take them; only the (item, batch) `groups` when given. A sale that ships
	from nowhere takes no stock.

	`as_user` sees only the items and stock the user may read.
	"""
	required = _tracked_quantities(invoice.items, as_user)
	if groups is not None:
		required = {key: quantity for key, quantity in required.items() if key in groups}
	location = default_location(invoice)
	if not required or not location:
		return []
	keys = {(item, location, batch) for item, batch in required}
	available = available_quantities(keys, _stock_date(invoice), as_user=as_user)
	precision = frappe.get_precision("Books Sales Invoice Item", "stock_qty")
	shortfalls = []
	for (item, batch), quantity in required.items():
		needed, held = flt(quantity, precision), flt(available[item, location, batch], precision)
		if needed > held:
			shortfalls.append(
				{
					"item_code": item,
					"batch_no": batch or None,
					"required": needed,
					"available": held,
					"shortfall": flt(needed - held, precision),
					"message": insufficient_stock_message(item, location, batch, held, needed),
				}
			)
	return shortfalls


def validate_sale_batch_stock(invoice):
	"""Reject a sale or quote whose rows of a batch together need more than the batch holds where it ships from.

	Only batches with a new or edited row are checked: stock that left after a save does not block the draft.
	"""
	if invoice.transaction_type not in ("sales", "quote") or invoice.get("return_against"):
		return
	if not frappe.db.get_single_value("Books Inventory Settings", "enable_batches"):
		return
	groups = {(row.item_code, row.batch_no) for row in _edited_batch_rows(invoice)}
	# Read as the system: the rule binds every saver.
	if groups and (shortfalls := stock_shortfalls(invoice, groups)):
		frappe.throw(shortfalls[0]["message"])


def _edited_batch_rows(invoice):
	"""Rows with a batch that are new, or whose batch or quantity changed since the last save."""
	previous = invoice.get_doc_before_save()
	saved = {row.name: (row.batch_no, flt(row.stock_qty)) for row in previous.items} if previous else {}
	return [
		row
		for row in invoice.items
		if row.item_code and row.batch_no and saved.get(row.name) != (row.batch_no, flt(row.stock_qty))
	]


def validate_pos_stock(invoice):
	"""Reject a POS sale that needs more of an item, or batch, than the POS location holds.

	Read as the system: the rule binds every cashier, whatever stock they may read.
	"""
	if shortfalls := stock_shortfalls(invoice):
		frappe.throw(shortfalls[0]["message"])


def _stock_date(invoice):
	"""When a sale's transfer takes its stock: at its posting time, except a POS sale's, dated at checkout, and
	a quote's, which ships later."""
	if invoice.doctype != "Books Sales Invoice" or invoice.get("is_pos") or not invoice.get("posting_date"):
		return now_datetime()
	return posting_datetime(invoice.posting_date, invoice.posting_time)


def _tracked_quantities(rows, as_user=False):
	"""Sum the invoice rows' stock quantities of stock-tracked items by item and batch; `as_user` sees only the
	items the user may read."""
	names = sorted({row.get("item_code") for row in rows if row.get("item_code")})
	if not names:
		return {}
	read = frappe.get_list if as_user else frappe.get_all
	tracked = set(read("Books Item", filters={"name": ["in", names], "is_stock_item": 1}, pluck="name"))
	quantities = defaultdict(as_decimal)
	for row in rows:
		if row.get("item_code") in tracked:
			quantities[row.get("item_code"), row.get("batch_no") or ""] += as_decimal(row.get("stock_qty"))
	return quantities
