"""Stock levels: what the stock ledger holds of each item and batch."""

from collections import defaultdict

import frappe
from frappe.utils import get_datetime

from frappe_books.accounting.money import as_decimal

LEDGER = "Books Stock Ledger Entry"


def entry_below_zero(keys, date):
	"""Return the first ledger entry of the (item, warehouse, batch) keys, at or after the date, whose balance is
	below zero. A cancel reads it under its items' locks, with a locking read to see the postings before it."""
	if not keys:
		return None
	entries = frappe.db.get_values(
		LEDGER,
		{
			"item_code": ["in", sorted({key[0] for key in keys})],
			"warehouse": ["in", sorted({key[1] for key in keys})],
			"posting_datetime": [">=", date],
			"qty_after_transaction": ["<", 0],
		},
		["item_code", "warehouse", "batch_no", "voucher_no"],
		as_dict=True,
		order_by="posting_datetime asc, name asc",
		for_update=True,
	)
	return next(
		(entry for entry in entries if (entry.item_code, entry.warehouse, entry.batch_no or "") in keys), None
	)


def serial_entry_below_zero(serial_numbers, date):
	"""Return the first ledger entry of the (item, serial number) pairs, at or after the date, that takes a
	serial number out of a warehouse it is not in, in ledger order. A cancel reads them as `entry_below_zero`
	does."""
	if not serial_numbers:
		return None
	entries = frappe.db.get_values(
		LEDGER,
		{
			"item_code": ["in", sorted({key[0] for key in serial_numbers})],
			"serial_no": ["in", sorted({key[1] for key in serial_numbers})],
		},
		["item_code", "warehouse", "serial_no", "actual_qty", "posting_datetime", "voucher_no"],
		as_dict=True,
		order_by="posting_datetime asc, name asc",
		for_update=True,
	)
	balances = defaultdict(as_decimal)
	for entry in entries:
		key = (entry.item_code, entry.warehouse, entry.serial_no)
		balances[key] += as_decimal(entry.actual_qty)
		if balances[key] < 0 and get_datetime(entry.posting_datetime) >= date:
			return entry
	return None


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
		# A grouped column: the ledger's default order is not one.
		order_by="item_code",
	)
	levels = defaultdict(as_decimal)
	for row in rows:
		levels[row.item_code, row.batch_no or ""] += as_decimal(row.actual_qty)
	return levels


def shortages(required, date, *, as_user=False, for_update=False):
	"""Map each (item, warehouse, batch) key of `required` that needs more than its stock at the date, as a
	posting checks it, to its (required, available) quantities.

	Both are sums of stored quantities, so they compare exactly: the ledger never goes below zero.
	"""
	available = available_quantities(required, date, as_user=as_user, for_update=for_update)
	return {
		key: (quantity, available[key]) for key, quantity in required.items() if quantity > available[key]
	}


def available_quantities(keys, date, *, as_user=False, for_update=False):
	"""Map each (item, warehouse, batch) key to its stock at the date, capped by the lowest balance of its later
	entries, as a posting checks it. `as_user` counts only the ledger entries the user may read.

	`for_update` reads with locking reads, which see what other postings committed after this request's first
	read: a posting holds its items' locks, and a plain read keeps the older snapshot.
	"""
	available = defaultdict(as_decimal)
	if not keys:
		return available
	for key, total in _key_totals(keys, "SUM", "actual_qty", ["<=", date], as_user, for_update):
		available[key] += total
	lowest = {}
	for key, balance in _key_totals(keys, "MIN", "qty_after_transaction", [">", date], as_user, for_update):
		lowest[key] = min(lowest.get(key, balance), balance)
	for key, balance in lowest.items():
		available[key] = min(available[key], balance)
	return available


def _key_totals(keys, aggregate, field, posting, as_user, for_update):
	"""Yield each (item, warehouse, batch) group of the keys' items and warehouses with its aggregate; batch ""
	holds the stock without a batch."""
	filters = {
		"item_code": ["in", sorted({key[0] for key in keys})],
		"warehouse": ["in", sorted({key[1] for key in keys})],
		"posting_datetime": posting,
	}
	if for_update:
		return _locked_key_totals(filters, aggregate, field)
	read = frappe.get_list if as_user else frappe.get_all
	rows = read(
		LEDGER,
		filters=filters,
		fields=["item_code", "warehouse", "batch_no", {aggregate: field, "as": "value"}],
		group_by="item_code, warehouse, batch_no",
		order_by="item_code",
	)
	return (((row.item_code, row.warehouse, row.batch_no or ""), as_decimal(row.value)) for row in rows)


def _locked_key_totals(filters, aggregate, field):
	"""Lock the matching entries and aggregate them here, as PostgreSQL refuses a grouped locking read."""
	rows = frappe.db.get_values(
		LEDGER, filters, ["item_code", "warehouse", "batch_no", field], order_by=None, for_update=True
	)
	values = defaultdict(list)
	for item, location, batch, value in rows:
		values[item, location, batch or ""].append(as_decimal(value))
	combine = sum if aggregate == "SUM" else min
	return ((key, combine(group)) for key, group in values.items())
