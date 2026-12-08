"""Stock levels: what the stock ledger holds of each item and batch."""

from collections import defaultdict

import frappe
from frappe.query_builder.functions import Coalesce, Min, Sum
from frappe.utils import get_datetime

from frappe_books.accounting.money import as_decimal

LEDGER = "Books Stock Ledger Entry"


def stock_levels(items, location=None, date=None, *, as_user=False):
	"""Map (item, batch) to its stock, of every item when `items` is None, at the location and up to the date
	when given; batch "" holds the stock without a batch. `as_user` counts only the ledger entries the user may
	read."""
	if items is not None and not items:
		return defaultdict(as_decimal)
	filters = {"item_code": ["in", sorted(items)]} if items else {}
	if location:
		filters["warehouse"] = location
	if date:
		filters["posting_datetime"] = ["<=", get_datetime(date)]
	read = frappe.get_list if as_user else frappe.get_all
	rows = read(
		LEDGER,
		filters=filters,
		fields=["item_code", "batch_no", {"SUM": "actual_qty", "as": "actual_qty"}],
		group_by="item_code, batch_no",
	)
	levels = defaultdict(as_decimal)
	for row in rows:
		levels[row.item_code, row.batch_no or ""] += as_decimal(row.actual_qty)
	return levels


def available_quantities(keys, date):
	"""Map each (item, warehouse, batch) key to its stock at the date, capped by the lowest balance of its later
	entries, as a posting checks it."""
	if not keys:
		return defaultdict(as_decimal)
	sle = frappe.qb.DocType(LEDGER)
	available = defaultdict(
		as_decimal, _key_totals(sle, keys, Sum(sle.actual_qty), sle.posting_datetime <= date)
	)
	for key, lowest in _key_totals(
		sle, keys, Min(sle.qty_after_transaction), sle.posting_datetime > date
	).items():
		available[key] = min(available[key], lowest)
	return available


def _key_totals(sle, keys, aggregate, condition):
	batch = Coalesce(sle.batch_no, "")
	rows = (
		frappe.qb.from_(sle)
		.select(sle.item_code, sle.warehouse, batch, aggregate)
		.where(
			sle.item_code.isin(sorted({key[0] for key in keys}))
			& sle.warehouse.isin(sorted({key[1] for key in keys}))
			& condition
		)
		.groupby(sle.item_code, sle.warehouse, batch)
	).run()
	return {(item, location, batch): as_decimal(value) for item, location, batch, value in rows}
