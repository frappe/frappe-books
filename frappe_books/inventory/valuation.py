"""FIFO stock valuation stored on each stock ledger entry.

Postings run under their items' locks and read the ledger with locking reads: a plain read keeps the snapshot
from this request's first read, which misses what the posting before it committed.
"""

import json
from collections import defaultdict, deque
from decimal import ROUND_HALF_UP

import frappe
from frappe.query_builder import Order
from frappe.utils import flt

from frappe_books.accounting.money import (
	RATE_PRECISION,
	as_decimal,
	currency_unit,
	plain_number,
	rate_rounded,
	rounded,
)

DOCTYPE = "Books Stock Ledger Entry"
KEY_FIELDS = ["item_code", "warehouse", "batch_no"]
STATE_FIELDS = [
	"name",
	"posting_datetime",
	"actual_qty",
	"incoming_rate",
	"qty_after_transaction",
	"stock_value",
	"stock_queue",
]
# A purchase return sends stock back at the rate it came in at, zero included, as ERPNext's
# is_return_purchase_entry does; other stock leaves at its FIFO cost.
FIXED_RATE_VOUCHERS = ("Books Purchase Receipt",)


def insert_entry(values, value=None):
	"""Insert a stock ledger entry with its FIFO state and restate later entries; return it and the restated transactions.

	Stock that comes in at a `value` adds that value, not its quantity at its rate rounded.
	"""
	values = frappe._dict(values)
	previous = _entry_before(values, values.posting_datetime)
	state = next_state(
		previous, values.actual_qty, values.incoming_rate, currency_unit(), _outgoing_rate(values), value
	)
	entry = frappe.get_doc({"doctype": DOCTYPE, **values, **state}).insert(ignore_permissions=True)
	return entry, restate_after(entry, entry)


def delete_entries(voucher_type, voucher_no):
	"""Delete a transaction's stock ledger entries and restate later entries; return the restated transactions."""
	reference = {"voucher_type": voucher_type, "voucher_no": voucher_no}
	entries = frappe.get_all(
		DOCTYPE,
		filters=reference,
		fields=["name", "posting_datetime", *KEY_FIELDS],
		order_by="posting_datetime asc, name asc",
	)
	frappe.db.delete(DOCTYPE, reference)
	first_entries = {}
	for entry in entries:
		first_entries.setdefault(tuple(entry[field] or "" for field in KEY_FIELDS), entry)
	restated = set()
	for entry in first_entries.values():
		restated |= restate_after(entry, _entry_before(entry, entry.posting_datetime, entry.name))
	return restated


def restate_after(anchor, previous):
	"""Recompute the stored state of the entries that follow the anchor in its stock key.

	Return the (voucher_type, voucher_no) of the transactions whose stock value changed.
	"""
	restated = set()
	unit = currency_unit()
	for entry in _entries_after(anchor):
		state = next_state(
			previous, entry.actual_qty, entry.incoming_rate, unit, _outgoing_rate(entry), _posted_value(entry)
		)
		if _restates(entry, state):
			restated.add((entry.voucher_type, entry.voucher_no))
		frappe.db.set_value(DOCTYPE, entry.name, state, update_modified=False)
		previous = frappe._dict(state)
	return restated


def revalue_entries(entries, rates, values=None):
	"""Give incoming entries new rates, and the new values given, and restate the entries after them.

	Return the (voucher_type, voucher_no) of the transactions whose stock value changed.
	"""
	restated = set()
	unit = currency_unit()
	values = values or {}
	for entry in entries:
		rate = rate_rounded(rates[entry.name])
		value = values.get(entry.name)
		if same_rate(rate, entry.incoming_rate) and value in (None, as_decimal(entry.stock_value_difference)):
			continue
		state = next_state(
			_entry_before(entry, entry.posting_datetime, entry.name),
			entry.actual_qty,
			rate,
			unit,
			value=value,
		)
		frappe.db.set_value(DOCTYPE, entry.name, {"incoming_rate": rate, **state}, update_modified=False)
		restated.add((entry.voucher_type, entry.voucher_no))
		restated |= restate_after(entry, frappe._dict(state))
	return restated


def _outgoing_rate(entry):
	"""The fixed rate the entry's stock leaves at, if any."""
	if entry.voucher_type in FIXED_RATE_VOUCHERS and as_decimal(entry.actual_qty) < 0:
		return as_decimal(entry.outgoing_rate)
	return None


def _posted_value(entry):
	"""The value stock that came in keeps when earlier entries change: only a revaluation changes it."""
	return entry.stock_value_difference if as_decimal(entry.actual_qty) > 0 else None


def _restates(entry, state):
	"""Whether the entry's new state moves another value, or stock out at another rate, which the stock it
	moves to or a return takes."""
	if state["stock_value_difference"] != as_decimal(entry.stock_value_difference):
		return True
	return not same_rate(state.get("incoming_rate", entry.incoming_rate), entry.incoming_rate)


def same_rate(rate, stored_rate):
	"""Whether the rate is the one stored, which SQLite reads back as the nearest float."""
	return flt(rate, RATE_PRECISION) == flt(stored_rate, RATE_PRECISION)


def next_state(previous, quantity, rate, unit, outgoing_rate=None, value=None):
	"""Return the FIFO state after an entry of `quantity` at `rate`, with its value rounded to `unit`.

	Stock with an `outgoing_rate`, zero included, leaves at that rate, not at the FIFO cost. Stock that
	leaves keeps the rate it left at to 9 decimals; only its value is rounded to the currency. Stock that
	comes in at a `value`, like a transfer's, adds that value, with its layer at `rate`.
	"""
	quantity = as_decimal(quantity)
	opening_value = as_decimal(previous.stock_value) if previous else as_decimal(0)
	balance_qty = (as_decimal(previous.qty_after_transaction) if previous else as_decimal(0)) + quantity
	layers = deque(
		[as_decimal(layer_quantity), as_decimal(layer_rate)]
		for layer_quantity, layer_rate in json.loads(previous.stock_queue if previous else "[]")
	)
	if quantity < 0 and outgoing_rate is not None:
		moved_value = _remove_at_rate(layers, -quantity, as_decimal(outgoing_rate))
	else:
		moved_value = _consume_layers(layers, quantity, as_decimal(rate))
	value_change = moved_value.quantize(unit, rounding=ROUND_HALF_UP) if value is None else as_decimal(value)
	if quantity < 0 and balance_qty == 0:
		# Clear the cents left behind by rounding each outgoing entry.
		value_change = -opening_value
	state = {
		"stock_value_difference": value_change,
		"qty_after_transaction": balance_qty,
		"stock_value": opening_value + value_change,
		"stock_queue": json.dumps([[plain_number(value) for value in layer] for layer in layers]),
	}
	if quantity < 0:
		state["incoming_rate"] = rate_rounded(moved_value / quantity)
	return state


def transaction_stock_value(transaction):
	"""Return the value a stock transaction moved into stock, negative when it took stock out."""
	values = frappe.db.get_values(
		DOCTYPE,
		{"voucher_type": transaction.doctype, "voucher_no": transaction.name},
		"stock_value_difference",
		pluck=True,
		for_update=True,
	)
	return rounded(sum((as_decimal(value) for value in values), as_decimal(0)))


def stock_value_on(date):
	"""Return the value of all stock up to the date, rounded to the currency."""
	rows = frappe.get_all(
		DOCTYPE,
		filters={"posting_date": ["<=", date]},
		fields=[{"SUM": "stock_value_difference", "as": "value"}],
		order_by=None,
	)
	return rounded(rows[0].value)


def transaction_entries(voucher_type, voucher_nos):
	"""Return the transactions' stock ledger entries, each transaction's in the order it made them."""
	return frappe.db.get_values(
		DOCTYPE,
		{"voucher_type": voucher_type, "voucher_no": ["in", voucher_nos]},
		[
			"name",
			"posting_datetime",
			*KEY_FIELDS,
			"actual_qty",
			"incoming_rate",
			"stock_value_difference",
			"voucher_type",
			"voucher_no",
			"voucher_detail_no",
		],
		as_dict=True,
		order_by="voucher_no asc, name asc",
		for_update=True,
	)


def outgoing_rates(voucher_type, voucher_nos):
	"""Map (transaction, row) and (transaction, item, batch) to the average rate at which each transaction
	took stock out."""
	return _average_rates(voucher_type, voucher_nos, ["<", 0])


def incoming_rates(voucher_type, voucher_nos):
	"""Map (transaction, row) and (transaction, item, batch) to the average rate each transaction brought
	stock in at."""
	return _average_rates(voucher_type, voucher_nos, [">", 0])


def _average_rates(voucher_type, voucher_nos, direction):
	"""Average the entries' own rates, not their rounded values, so a return finds the stock at that rate,
	as in ERPNext."""
	entries = frappe.db.get_values(
		DOCTYPE,
		{
			"voucher_type": voucher_type,
			"voucher_no": ["in", voucher_nos],
			"actual_qty": direction,
		},
		[
			"voucher_no",
			"voucher_detail_no",
			"item_code",
			"batch_no",
			"incoming_rate",
			"actual_qty",
		],
		as_dict=True,
		order_by=None,
		for_update=True,
	)
	values = defaultdict(as_decimal)
	quantities = defaultdict(as_decimal)
	for entry in entries:
		# Entries from before entries named their rows have only the item key.
		keys = [(entry.voucher_no, entry.item_code, entry.batch_no or "")]
		if entry.voucher_detail_no:
			keys.append((entry.voucher_no, entry.voucher_detail_no))
		for key in keys:
			values[key] += as_decimal(entry.incoming_rate) * as_decimal(entry.actual_qty)
			quantities[key] += as_decimal(entry.actual_qty)
	return {key: values[key] / quantities[key] for key in values}


def _entry_before(row, posting_datetime, name=None):
	"""Return the latest entry of the row's stock key before a position; a new entry goes last on its date."""
	sle = frappe.qb.DocType(DOCTYPE)
	same_date = sle.posting_datetime == posting_datetime
	if name:
		same_date &= sle.name < name
	entries = (
		_key_query(sle, row)
		.select(*STATE_FIELDS)
		.where((sle.posting_datetime < posting_datetime) | same_date)
		.orderby(sle.posting_datetime, order=Order.desc)
		.orderby(sle.name, order=Order.desc)
		.limit(1)
	).run(as_dict=True)
	return entries[0] if entries else None


def _entries_after(anchor):
	sle = frappe.qb.DocType(DOCTYPE)
	return (
		_key_query(sle, anchor)
		.select(
			*STATE_FIELDS, sle.outgoing_rate, sle.stock_value_difference, sle.voucher_type, sle.voucher_no
		)
		.where(
			(sle.posting_datetime > anchor.posting_datetime)
			| ((sle.posting_datetime == anchor.posting_datetime) & (sle.name > anchor.name))
		)
		.orderby(sle.posting_datetime)
		.orderby(sle.name)
	).run(as_dict=True)


def _key_query(sle, row):
	"""Lock and select the entries of the row's stock key."""
	batch = (sle.batch_no == row.batch_no) if row.batch_no else (sle.batch_no.isnull() | (sle.batch_no == ""))
	return (
		frappe.qb.from_(sle)
		.where((sle.item_code == row.item_code) & (sle.warehouse == row.warehouse) & batch)
		.for_update()
	)


def _consume_layers(queue, quantity, rate):
	if quantity > 0:
		queue.append([quantity, rate])
		return quantity * rate
	value_change = as_decimal(0)
	remaining = abs(quantity)
	while remaining and queue:
		layer_quantity, layer_rate = queue[0]
		taken = min(remaining, layer_quantity)
		value_change -= taken * layer_rate
		remaining -= taken
		if layer_quantity > taken:
			queue[0][0] = layer_quantity - taken
		else:
			queue.popleft()
	# Stock that was never received is valued at the entry's own rate.
	return value_change - remaining * rate


def _remove_at_rate(queue, quantity, rate):
	"""Take stock out of the layers at a fixed rate first, then of the oldest layers at their own
	rates, as ERPNext does."""
	value_change = as_decimal(0)
	remaining = quantity
	for layer in queue:
		if layer[1] == rate and remaining:
			taken = min(remaining, layer[0])
			layer[0] -= taken
			remaining -= taken
			value_change -= taken * rate
	layers = [layer for layer in queue if layer[0]]
	queue.clear()
	queue.extend(layers)
	return value_change + _consume_layers(queue, -remaining, rate)
