from decimal import Decimal

import frappe
from frappe import _

from frappe_books.accounting import ledger
from frappe_books.accounting.money import as_decimal, rounded
from frappe_books.accounting.returns import RETURN_ROW_FIELD
from frappe_books.inventory import entry_costs, valuation
from frappe_books.inventory.stock import parse_serial_numbers

# The Books Inventory Settings account each stock document moves its stock value against.
STOCK_COUNTER_ACCOUNTS = {
	"Books Shipment": "cost_of_goods_sold",
	"Books Purchase Receipt": "stock_received_but_not_billed",
	"Books Stock Movement": "stock_adjustment",
}

# The rates of a return's original and the row field they value the return by.
RETURN_RATES = {
	"Books Shipment": (valuation.outgoing_rates, "rate"),
	"Books Purchase Receipt": (valuation.incoming_rates, "outgoing_rate"),
}


def post(transaction):
	"""Add a submitted transaction's stock ledger entries and post their value, then repost what they restated.

	Outgoing rows post first, so a manufacture's products can take the cost consumed.
	"""
	rows = _valued_rows(transaction)
	produced = [row for row in rows if not row["from_location"]]
	restated = _create_entries(transaction, [row for row in rows if row["from_location"]])
	if transaction.get("movement_type") == "Manufacture":
		entry_costs.rate_products(transaction, produced)
	restated |= _create_entries(transaction, produced)
	_post_stock_value(transaction)
	_store_costs(transaction)
	_repost(restated)


def cancel(transaction):
	"""Remove a cancelled transaction's stock ledger entries and reverse their posting, then repost what they restated."""
	for row in transaction.transfer_rows():
		_update_serial_statuses(transaction, row, cancel=True)
	restated = valuation.delete_entries(transaction.doctype, transaction.name)
	ledger.reverse_entries(transaction)
	_repost(restated)


def delete(transaction):
	"""Delete a transaction's stock ledger and ledger entries, then repost what they restated."""
	_repost(valuation.delete_entries(transaction.doctype, transaction.name))
	ledger.delete_entries(transaction)


def stock_account_balances(account, date):
	"""Return a stock account's ledger balance and the stock value it holds up to the date.

	All stock value posts to the Stock In Hand account, so another stock account holds none.
	"""
	holds_stock = account == frappe.db.get_single_value("Books Inventory Settings", "stock_in_hand")
	stock_value = valuation.stock_value_on(date) if holds_stock else as_decimal(0)
	return ledger.account_balance(account, date), stock_value


def _valued_rows(transaction):
	"""Return the transaction's rows, with a return valued at the cost its original moved.

	A sales return takes stock back at the cost its shipment took out; a purchase
	return sends it back at the cost it was received at, as ERPNext does.
	"""
	rows = transaction.transfer_rows()
	original = transaction.get("return_against")
	if not original:
		return rows
	original_rates, field = RETURN_RATES[transaction.doctype]
	rates = original_rates(transaction.doctype, [original])
	original_rows = _original_rows(transaction.doctype, [transaction.name])
	for row in rows:
		row[field] = _original_rate(rates, original, original_rows.get(row["reference_row"]), row)
	return rows


def _original_rows(doctype, names):
	"""Map each row of the returns to the original row it takes back, read with a locking read: a repost
	may run after a return committed since this request's first read."""
	return dict(
		frappe.db.get_values(
			frappe.get_meta(doctype).get_field("items").options,
			{"parent": ["in", names], RETURN_ROW_FIELD: ["is", "set"]},
			["name", RETURN_ROW_FIELD],
			order_by=None,
			for_update=True,
		)
	)


def _original_rate(rates, original, original_row, row):
	"""The rate of the original row a return row takes back, as ERPNext values a return. An unlinked row,
	or an original from before entries named their rows, takes its item's rate in the original."""
	key = (original, original_row)
	return rates[key] if key in rates else rates[original, row["item"], row["batch"] or ""]


def _create_entries(transaction, rows):
	"""Insert the rows' stock ledger entries and return the other transactions they restated."""
	restated = set()
	for row in rows:
		serial_numbers = _update_serial_statuses(transaction, row, cancel=False)
		if serial_numbers:
			values = _unit_values(row["rate"], len(serial_numbers))
			for serial_number, value in zip(serial_numbers, values, strict=True):
				restated |= _create_location_entries(transaction, row, Decimal(1), serial_number, value)
		else:
			quantity = abs(as_decimal(row["quantity"]))
			restated |= _create_location_entries(transaction, row, quantity, None)
	restated.discard((transaction.doctype, transaction.name))
	return restated


def _unit_values(rate, count):
	"""What each of `count` units at the rate brings in: the step it adds to the running total rounded, so the
	units add up to the row's value, as `_company_amounts` spreads an invoice's total over its rows."""
	rate = as_decimal(rate)
	return [rounded(rate * unit) - rounded(rate * (unit - 1)) for unit in range(1, count + 1)]


def _create_location_entries(transaction, row, quantity, serial_number, value=None):
	"""Move the quantity out of the source location and into the target; stock coming in from outside adds the
	`value` given, else its quantity at the row's rate."""
	restated = set()
	rate = as_decimal(row["rate"])
	if row.get("from_location"):
		entry, taken = _create_entry(transaction, row, row["from_location"], -quantity, serial_number, rate)
		restated |= taken
		# Stock moved between locations keeps the rate it left at and the value it took out.
		rate, value = as_decimal(entry.rate), -as_decimal(entry.value_change)
	if row.get("to_location"):
		_entry, added = _create_entry(
			transaction, row, row["to_location"], quantity, serial_number, rate, value
		)
		restated |= added
	return restated


def _create_entry(transaction, row, location, quantity, serial_number, rate, value=None):
	return valuation.insert_entry(
		{
			"date": transaction.date,
			"location": location,
			"batch": row.get("batch"),
			"serial_number": serial_number,
			"item": row["item"],
			"rate": rate,
			# Only stock leaving takes a fixed outgoing rate.
			"outgoing_rate": row.get("outgoing_rate") if quantity < 0 else None,
			"quantity": quantity,
			"reference_type": transaction.doctype,
			"reference_name": transaction.name,
			"reference_row": row["reference_row"],
		},
		value,
	)


def _update_serial_statuses(transaction, row, cancel):
	"""Create arriving serial numbers and set the status the row leaves them in; return them."""
	serial_numbers = parse_serial_numbers(row.get("serial_number"))
	if not serial_numbers:
		return serial_numbers
	if row.get("to_location") and not cancel:
		_create_serial_numbers(row["item"], serial_numbers)
	frappe.db.set_value(
		"Books Serial Number",
		{"name": ["in", serial_numbers]},
		"status",
		_serial_status(transaction, row, cancel),
	)
	return serial_numbers


def _create_serial_numbers(item, serial_numbers):
	existing = set(
		frappe.get_all("Books Serial Number", filters={"name": ["in", serial_numbers]}, pluck="name")
	)
	for serial_number in serial_numbers:
		if serial_number not in existing:
			frappe.get_doc({"doctype": "Books Serial Number", "name": serial_number, "item": item}).insert(
				ignore_permissions=True
			)


def _serial_status(transaction, row, cancel):
	if cancel and row.get("from_location"):
		return "Active"
	# Stock leaves: shipped or issued, or taken back out by cancelling a return or receipt.
	if cancel or (row.get("from_location") and not row.get("to_location")):
		return "Delivered" if transaction.doctype == "Books Shipment" else "Inactive"
	return "Active"


def _post_stock_value(transaction):
	"""Post the value the transaction's stock ledger entries moved against its counter account."""
	value = valuation.transaction_stock_value(transaction)
	if value == 0:
		return
	_validate_value_direction(transaction, value)
	settings = frappe.get_single("Books Inventory Settings")
	stock = settings.stock_in_hand
	counter = settings.get(STOCK_COUNTER_ACCOUNTS[transaction.doctype])
	if not stock or not counter:
		frappe.throw(_("Set all inventory ledger accounts in Books Inventory Settings."))
	debit, credit = (stock, counter) if value > 0 else (counter, stock)
	posting = ledger.LedgerPosting(transaction)
	posting.debit(debit, abs(value))
	posting.credit(credit, abs(value))
	posting.post()


def _validate_value_direction(transaction, value):
	if transaction.doctype == "Books Stock Movement":
		# A manufacture can add or remove value; an issue or a receipt moves it one way only.
		return
	takes_stock_out = (transaction.doctype == "Books Shipment") != bool(transaction.return_against)
	if (value < 0) != takes_stock_out:
		frappe.throw(
			_("{0} would move stock value the wrong way by {1}. Check its items for negative stock.").format(
				transaction.name, value
			)
		)


def _store_costs(transaction):
	if transaction.doctype == "Books Stock Movement":
		entry_costs.store_costs(transaction)


def _repost(restated):
	"""Revalue the stock valued from restated transactions, then post the value of every changed one again."""
	for doctype, name in sorted(_revalue_dependents(restated)):
		if doctype in STOCK_COUNTER_ACCOUNTS:
			# A locking read: the transaction may have been posted after this request's first read.
			transaction = frappe.get_doc(doctype, name, for_update=True)
			ledger.delete_entries(transaction)
			_post_stock_value(transaction)
			_store_costs(transaction)


def _revalue_dependents(restated):
	"""Pass restated costs on to the stock that material transfers, manufactures and sales returns took in at them.

	Return every transaction whose stock value changed.
	"""
	changed = set(restated)
	pending = set(restated)
	while pending:
		pending = (
			_revalue_transfers(pending)
			| entry_costs.revalue_manufactures(pending)
			| _revalue_returns(pending)
		)
		changed |= pending
	return changed


def _revalue_transfers(references):
	"""Bring in the stock of restated material transfers at the cost it now leaves with."""
	transfers = entry_costs.stock_movements(references, "MaterialTransfer")
	if not transfers:
		return set()
	entries = valuation.transaction_entries("Books Stock Movement", transfers)
	rates, values = {}, {}
	for entry in entries:
		# Each incoming entry follows the outgoing entry it takes its rate and value from.
		if as_decimal(entry.quantity) < 0:
			rate, value = as_decimal(entry.rate), -as_decimal(entry.value_change)
		else:
			rates[entry.name], values[entry.name] = rate, value
	return valuation.revalue_entries([entry for entry in entries if entry.name in rates], rates, values)


def _revalue_returns(references):
	"""Take back the stock of sales returns at the cost their restated shipments now take out."""
	shipments = [name for doctype, name in references if doctype == "Books Shipment"]
	if not shipments:
		return set()
	returns = dict(
		frappe.db.get_values(
			"Books Shipment",
			{"return_against": ["in", shipments], "docstatus": 1},
			["name", "return_against"],
			order_by=None,
			for_update=True,
		)
	)
	costs = valuation.outgoing_rates("Books Shipment", list(set(returns.values())))
	entries = valuation.transaction_entries("Books Shipment", list(returns))
	original_rows = _original_rows("Books Shipment", list(returns))
	rates = {
		entry.name: _original_rate(
			costs, returns[entry.reference_name], original_rows.get(entry.reference_row), entry
		)
		for entry in entries
	}
	return valuation.revalue_entries(entries, rates)
