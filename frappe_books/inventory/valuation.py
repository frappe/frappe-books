"""FIFO stock valuation stored on each stock ledger entry.

Postings run under their items' locks and read the ledger with locking reads: a plain read keeps the snapshot
from this request's first read, which misses what the posting before it committed.
"""

import json
from collections import defaultdict, deque
from decimal import ROUND_HALF_UP

import frappe
from frappe.query_builder import Order
from frappe.utils import add_days, flt, getdate

from frappe_books.accounting.money import (
	RATE_PRECISION,
	as_decimal,
	currency_unit,
	plain_number,
	rate_rounded,
	rounded,
)

DOCTYPE = "Books Stock Ledger Entry"
KEY_FIELDS = ["item", "location", "batch"]
STATE_FIELDS = ["name", "date", "quantity", "rate", "balance_quantity", "balance_value", "stock_queue"]
# A purchase return sends stock back at the rate it came in at, zero included, as ERPNext's
# is_return_purchase_entry does; other stock leaves at its FIFO cost.
FIXED_RATE_REFERENCES = ("Books Purchase Receipt",)


def insert_entry(values, value=None):
	"""Insert a stock ledger entry with its FIFO state and restate later entries; return it and the restated transactions.

	Stock that comes in at a `value` adds that value, not its quantity at its rate rounded.
	"""
	values = frappe._dict(values)
	previous = _entry_before(values, values.date)
	state = next_state(previous, values.quantity, values.rate, currency_unit(), _outgoing_rate(values), value)
	entry = frappe.get_doc({"doctype": DOCTYPE, **values, **state}).insert(ignore_permissions=True)
	return entry, restate_after(entry, entry)


def delete_entries(reference_type, reference_name):
	"""Delete a transaction's stock ledger entries and restate later entries; return the restated transactions."""
	reference = {"reference_type": reference_type, "reference_name": reference_name}
	entries = frappe.get_all(
		DOCTYPE, filters=reference, fields=["name", "date", *KEY_FIELDS], order_by="date asc, name asc"
	)
	frappe.db.delete(DOCTYPE, reference)
	first_entries = {}
	for entry in entries:
		first_entries.setdefault(tuple(entry[field] or "" for field in KEY_FIELDS), entry)
	restated = set()
	for entry in first_entries.values():
		restated |= restate_after(entry, _entry_before(entry, entry.date, entry.name))
	return restated


def restate_after(anchor, previous):
	"""Recompute the stored state of the entries that follow the anchor in its stock key.

	Return the (reference_type, reference_name) of the transactions whose stock value changed.
	"""
	restated = set()
	unit = currency_unit()
	for entry in _entries_after(anchor):
		state = next_state(
			previous, entry.quantity, entry.rate, unit, _outgoing_rate(entry), _posted_value(entry)
		)
		if _restates(entry, state):
			restated.add((entry.reference_type, entry.reference_name))
		frappe.db.set_value(DOCTYPE, entry.name, state, update_modified=False)
		previous = frappe._dict(state)
	return restated


def revalue_entries(entries, rates, values=None):
	"""Give incoming entries new rates, and the new values given, and restate the entries after them.

	Return the (reference_type, reference_name) of the transactions whose stock value changed.
	"""
	restated = set()
	unit = currency_unit()
	values = values or {}
	for entry in entries:
		rate = rate_rounded(rates[entry.name])
		value = values.get(entry.name)
		if same_rate(rate, entry.rate) and value in (None, as_decimal(entry.value_change)):
			continue
		state = next_state(
			_entry_before(entry, entry.date, entry.name), entry.quantity, rate, unit, value=value
		)
		frappe.db.set_value(DOCTYPE, entry.name, {"rate": rate, **state}, update_modified=False)
		restated.add((entry.reference_type, entry.reference_name))
		restated |= restate_after(entry, frappe._dict(state))
	return restated


def _outgoing_rate(entry):
	"""The fixed rate the entry's stock leaves at, if any."""
	if entry.reference_type in FIXED_RATE_REFERENCES and as_decimal(entry.quantity) < 0:
		return as_decimal(entry.outgoing_rate)
	return None


def _posted_value(entry):
	"""The value stock that came in keeps when earlier entries change: only a revaluation changes it."""
	return entry.value_change if as_decimal(entry.quantity) > 0 else None


def _restates(entry, state):
	"""Whether the entry's new state moves another value, or stock out at another rate, which the stock it
	moves to or a return takes."""
	if state["value_change"] != as_decimal(entry.value_change):
		return True
	return not same_rate(state.get("rate", entry.rate), entry.rate)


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
	opening_value = as_decimal(previous.balance_value) if previous else as_decimal(0)
	balance_quantity = (as_decimal(previous.balance_quantity) if previous else as_decimal(0)) + quantity
	layers = deque(
		[as_decimal(layer_quantity), as_decimal(layer_rate)]
		for layer_quantity, layer_rate in json.loads(previous.stock_queue if previous else "[]")
	)
	if quantity < 0 and outgoing_rate is not None:
		moved_value = _remove_at_rate(layers, -quantity, as_decimal(outgoing_rate))
	else:
		moved_value = _consume_layers(layers, quantity, as_decimal(rate))
	value_change = moved_value.quantize(unit, rounding=ROUND_HALF_UP) if value is None else as_decimal(value)
	if quantity < 0 and balance_quantity == 0:
		# Clear the cents left behind by rounding each outgoing entry.
		value_change = -opening_value
	state = {
		"value_change": value_change,
		"balance_quantity": balance_quantity,
		"balance_value": opening_value + value_change,
		"stock_queue": json.dumps([[plain_number(value) for value in layer] for layer in layers]),
	}
	if quantity < 0:
		state["rate"] = rate_rounded(moved_value / quantity)
	return state


def transaction_stock_value(transaction):
	"""Return the value a stock transaction moved into stock, negative when it took stock out."""
	values = frappe.db.get_values(
		DOCTYPE,
		{"reference_type": transaction.doctype, "reference_name": transaction.name},
		"value_change",
		pluck=True,
		for_update=True,
	)
	return rounded(sum((as_decimal(value) for value in values), as_decimal(0)))


def stock_value_on(date):
	"""Return the value of all stock up to the end of the date, rounded to the currency."""
	rows = frappe.get_all(
		DOCTYPE,
		filters={"date": ["<", add_days(getdate(date), 1)]},
		fields=[{"SUM": "value_change", "as": "value"}],
		order_by=None,
	)
	return rounded(rows[0].value)


def transaction_entries(reference_type, reference_names):
	"""Return the transactions' stock ledger entries, each transaction's in the order it made them."""
	return frappe.db.get_values(
		DOCTYPE,
		{"reference_type": reference_type, "reference_name": ["in", reference_names]},
		[
			"name",
			"date",
			*KEY_FIELDS,
			"quantity",
			"rate",
			"value_change",
			"reference_type",
			"reference_name",
			"reference_row",
		],
		as_dict=True,
		order_by="reference_name asc, name asc",
		for_update=True,
	)


def outgoing_rates(reference_type, reference_names):
	"""Map (transaction, row) and (transaction, item, batch) to the average rate at which each transaction
	took stock out."""
	return _average_rates(reference_type, reference_names, ["<", 0])


def incoming_rates(reference_type, reference_names):
	"""Map (transaction, row) and (transaction, item, batch) to the average rate each transaction brought
	stock in at."""
	return _average_rates(reference_type, reference_names, [">", 0])


def _average_rates(reference_type, reference_names, direction):
	"""Average the entries' own rates, not their rounded values, so a return finds the stock at that rate,
	as in ERPNext."""
	entries = frappe.db.get_values(
		DOCTYPE,
		{
			"reference_type": reference_type,
			"reference_name": ["in", reference_names],
			"quantity": direction,
		},
		["reference_name", "reference_row", "item", "batch", "rate", "quantity"],
		as_dict=True,
		order_by=None,
		for_update=True,
	)
	values = defaultdict(as_decimal)
	quantities = defaultdict(as_decimal)
	for entry in entries:
		# Entries from before entries named their rows have only the item key.
		keys = [(entry.reference_name, entry.item, entry.batch or "")]
		if entry.reference_row:
			keys.append((entry.reference_name, entry.reference_row))
		for key in keys:
			values[key] += as_decimal(entry.rate) * as_decimal(entry.quantity)
			quantities[key] += as_decimal(entry.quantity)
	return {key: values[key] / quantities[key] for key in values}


def _entry_before(row, date, name=None):
	"""Return the latest entry of the row's stock key before a position; a new entry goes last on its date."""
	sle = frappe.qb.DocType(DOCTYPE)
	same_date = sle.date == date
	if name:
		same_date &= sle.name < name
	entries = (
		_key_query(sle, row)
		.select(*STATE_FIELDS)
		.where((sle.date < date) | same_date)
		.orderby(sle.date, order=Order.desc)
		.orderby(sle.name, order=Order.desc)
		.limit(1)
	).run(as_dict=True)
	return entries[0] if entries else None


def _entries_after(anchor):
	sle = frappe.qb.DocType(DOCTYPE)
	return (
		_key_query(sle, anchor)
		.select(*STATE_FIELDS, sle.outgoing_rate, sle.value_change, sle.reference_type, sle.reference_name)
		.where((sle.date > anchor.date) | ((sle.date == anchor.date) & (sle.name > anchor.name)))
		.orderby(sle.date)
		.orderby(sle.name)
	).run(as_dict=True)


def _key_query(sle, row):
	"""Lock and select the entries of the row's stock key."""
	batch = (sle.batch == row.batch) if row.batch else (sle.batch.isnull() | (sle.batch == ""))
	return (
		frappe.qb.from_(sle)
		.where((sle.item == row.item) & (sle.location == row.location) & batch)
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
