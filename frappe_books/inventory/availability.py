from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import flt

from frappe_books.accounting.money import as_decimal, plain_number
from frappe_books.inventory.invoice_transfer import default_location
from frappe_books.inventory.stock_levels import stock_levels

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
	precision = frappe.get_precision("Books Stock Ledger Entry", "actual_qty")
	return [
		{"item_code": item, "batch_no": batch or None, "actual_qty": flt(quantity, precision)}
		for (item, batch), quantity in stock_levels(items, location, as_user=True).items()
	]


@frappe.whitelist()
def get_sale_shortfalls(items: list[dict], date: str | None = None, is_pos: bool = False) -> list[dict]:
	"""Return how much of each tracked item, or of its batch, a sale lacks where it ships from, on the date when given.

	`items` are invoice rows' item_code, batch_no and stock_qty.
	"""
	required, available = _sale_stock(items, date, is_pos)
	precision = frappe.get_precision("Books Sales Invoice Item", "stock_qty")
	shortfalls = (
		{
			"item_code": item,
			"batch_no": batch or None,
			"stock_qty": flt(flt(quantity, precision) - flt(available[item, batch], precision), precision),
		}
		for (item, batch), quantity in required.items()
	)
	return [shortfall for shortfall in shortfalls if shortfall["stock_qty"] > 0]


def validate_sale_batch_stock(invoice):
	"""Reject a sale's or quote's batch row that needs more than the batch has where the sale ships from.

	/books checks a row as its batch or quantity is edited, so only new and edited rows are checked.
	"""
	if invoice.transaction_type not in ("sales", "quote") or invoice.get("return_against"):
		return
	if not frappe.db.get_single_value("Books Inventory Settings", "enable_batches"):
		return
	rows = _edited_batch_rows(invoice)
	if not rows:
		return
	# Read as the system: the rule binds every saver.
	levels = stock_levels({row.item_code for row in rows}, default_location(invoice))
	for row in rows:
		available, required = levels[row.item_code, row.batch_no], as_decimal(row.stock_qty)
		if required > available:
			frappe.throw(
				_("Batch {0} only has {1} quantity available but {2} is required").format(
					row.batch_no, plain_number(available), plain_number(required)
				)
			)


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
	"""Reject a POS sale of a tracked item without a batch that the POS location has none of, as the POS does.

	Read as the system: the rule binds every cashier, whatever stock they may read.
	"""
	required = _tracked_quantities(invoice.items)
	levels = stock_levels({item for item, _batch in required}, default_location(invoice))
	available = _available(levels)
	for item, batch in required:
		if not batch and available[item, batch] <= 0:
			frappe.throw(_("Item {0} is out of stock (quantity is zero)").format(item))


def _sale_stock(rows, date, is_pos):
	"""Return what the rows need of each tracked item and batch, and the stock where the sale ships from."""
	required = _tracked_quantities(rows, as_user=True)
	if not required:
		return required, defaultdict(as_decimal)
	location = get_stock_location("Books Sales Invoice", is_pos)
	levels = stock_levels({item for item, _batch in required}, location, date, as_user=True)
	return required, _available(levels)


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


def _available(levels):
	"""Stock by item and batch; a row without a batch takes from all of the item's stock."""
	available = defaultdict(as_decimal)
	for (item, batch), quantity in levels.items():
		available[item, ""] += quantity
		if batch:
			available[item, batch] = quantity
	return available
