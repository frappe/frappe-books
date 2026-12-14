"""Stock row checks, availability, batches, and serial numbers."""

from collections import Counter, defaultdict

import frappe
from frappe import _
from frappe.model.naming import NamingSeries, parse_naming_series
from frappe.query_builder.functions import Min, Sum
from frappe.utils import get_datetime, getdate

from frappe_books.accounting.money import as_decimal, field_rounded, rounded
from frappe_books.inventory.units import populate_units
from frappe_books.series import ITEM_SERIES_DIGITS, new_item_names, series_pattern

LEDGER = "Books Stock Ledger Entry"


def validate_transfer_rows(transfers):
	"""Check row values, batches and serial numbers; stock levels are checked on submit."""
	if not transfers:
		frappe.throw(_("At least one stock item is required."))
	for transfer in transfers:
		_validate_row(transfer)
	_validate_tracked_items(transfers)
	validate_batches(transfers)
	_validate_serial_numbers(transfers)


def validate_batches(rows):
	"""Check each row names a batch of its item exactly when the item uses batches."""
	items = _item_settings(rows)
	batch_items = _items_of("Books Batch", [row.get("batch") for row in rows])
	for row in rows:
		_validate_batch(row, items[row["item"]], batch_items)


def validate_batch_expiry(transfers, date):
	"""Stock cannot move through a batch after its expiry date, as ERPNext refuses it."""
	batches = [row["batch"] for row in transfers if row.get("batch")]
	if not batches:
		return
	expired = frappe.get_all(
		"Books Batch",
		filters=[["name", "in", batches], ["expiry_date", "is", "set"], ["expiry_date", "<", getdate(date)]],
		fields=["name", "item"],
		limit=1,
	)
	if expired:
		frappe.throw(_("Batch {0} of Item {1} has expired.").format(expired[0].name, expired[0].item))


def validate_listed_serial_numbers(rows):
	"""Check the serial numbers rows list: of their item, one per stock unit, none twice. Rows without any pass."""
	listed = [
		{"item": row.item, "serial_number": row.serial_number, "quantity": row.quantity}
		for row in rows
		if row.item and row.serial_number
	]
	if listed:
		_validate_serial_numbers(listed)


def validate_serial_numbers_not_gone(rows):
	"""Reject serial numbers that were in stock and have left it; ones not yet received pass."""
	serial_numbers = sorted(set(_all_serial_numbers(rows)))
	if not serial_numbers:
		return
	sle = frappe.qb.DocType(LEDGER)
	gone = (
		frappe.qb.from_(sle)
		.select(sle.serial_number)
		.where(sle.serial_number.isin(serial_numbers))
		.groupby(sle.serial_number)
		.having(Sum(sle.quantity) <= 0)
	).run(pluck=True)
	if gone:
		frappe.throw(_("Serial number {0} has already left stock.").format(", ".join(sorted(gone))))


def create_series_batches(rows):
	"""Give rows of batch items without a batch a new batch named from the item's batch series.

	Runs in validate: Frappe checks links before any hook, and an empty batch passes.
	"""
	rows = [row for row in rows if row.item and not row.batch]
	batch_items = _items_with("has_batch", {row.item for row in rows})
	for row in rows:
		names = new_item_names("Books Batch", row.item, 1) if row.item in batch_items else []
		if names:
			frappe.get_doc({"doctype": "Books Batch", "name": names[0], "item": row.item}).insert()
			row.batch = names[0]


def create_series_serial_numbers(rows):
	"""Keep the serial numbers of rows of items with a serial number series in step with their quantity: add the
	missing ones from the series, and drop the last ones past the quantity that the series made.

	The serial numbers themselves are created when the stock arrives, on submit.
	"""
	series = _item_series({row.item for row in rows if row.item})
	for row in rows:
		if row.item not in series:
			continue
		serial_numbers = parse_serial_numbers(row.serial_number)
		quantity = int(abs(as_decimal(row.quantity)))
		if len(serial_numbers) < quantity:
			added = new_item_names("Books Serial Number", row.item, quantity - len(serial_numbers))
			row.serial_number = "\n".join(serial_numbers + added) or None
		elif len(serial_numbers) > quantity:
			kept = _drop_series_names(serial_numbers, quantity, series[row.item])
			row.serial_number = "\n".join(kept) or None


def _drop_series_names(serial_numbers, quantity, pattern):
	"""Drop serial numbers past the quantity from the end while the series made them for a draft: named from it
	with a number it gave out, and not created yet. Others stay, for the quantity check to refuse."""
	past = serial_numbers[quantity:]
	existing = set(frappe.get_all("Books Serial Number", filters={"name": ["in", past]}, pluck="name"))
	made = _given_out(past, pattern) - existing
	kept = list(serial_numbers)
	while len(kept) > quantity and kept[-1] in made:
		kept.pop()
	return kept


def _given_out(names, pattern):
	"""The names the series gave out: its prefix and suffix around a number it has counted up to."""
	marker = "\0"
	template = parse_naming_series(pattern, number_generator=lambda _name, _digits: marker)
	prefix, _, suffix = template.partition(marker)
	counted = NamingSeries(pattern).get_current_value()
	given = set()
	for name in names:
		number = name[len(prefix) : len(name) - len(suffix)]
		if name.startswith(prefix) and name.endswith(suffix) and number.isdigit() and int(number) <= counted:
			given.add(name)
	return given


def validate_stock_available(transfers, date, cancelled=None):
	"""Lock the items, then check that outgoing rows have the stock they take at the date; a cancel names its
	transaction as `cancelled`, a (doctype, name).

	The lock is held until commit, so concurrent postings of an item check and
	post one at a time; the checks read the ledger with locking reads to see the postings before them.
	"""
	_lock_items(transfers)
	outgoing = [row for row in transfers if row.get("from_location")]
	incoming = [row for row in transfers if not row.get("from_location")]
	_validate_quantities_available(outgoing, date)
	_validate_serial_numbers_available(outgoing, date)
	_validate_serial_numbers_not_in_stock(incoming, get_datetime(date), cancelled)


def validate_stock_kept(transfers, date):
	"""Check, once a cancel has restated the ledger, that no entry of the stock or serial numbers it took back
	went below zero, as ERPNext checks: an entry at the same time after the cancelled one also used its stock."""
	incoming = [row for row in transfers if row.get("to_location")]
	keys = {(row["item"], row["to_location"], row.get("batch") or "") for row in incoming}
	serial_numbers = {
		(row["item"], serial_number)
		for row in incoming
		for serial_number in parse_serial_numbers(row.get("serial_number"))
	}
	if entry := _entry_below_zero(keys, date) or _serial_entry_below_zero(serial_numbers, date):
		frappe.throw(
			_("{0} needs the stock of {1} in {2} that this cancels.").format(
				entry.reference_name, entry.item, entry.location
			)
		)


def reverse_transfers(transfers):
	"""Return the rows that undo the given transfers, to check stock before cancelling."""
	return [
		{
			**transfer,
			"from_location": transfer.get("to_location"),
			"to_location": transfer.get("from_location"),
		}
		for transfer in transfers
	]


def populate_stock_rows(rows, source_field=None, source_rows=None, rated_items=()):
	"""Fill item defaults and units on stock rows and return their total amount; a return's rows take the units
	of the `source_rows` they link to by `source_field`. Rows of `rated_items`, an invoice's, keep their rate,
	even a zero one."""
	populate_units(rows, source_field, source_rows)
	items = _item_defaults(rows)
	for row in rows:
		item = items.get(row.item)
		if not item:
			continue
		defaults = (
			("description", "hsn_code") if row.item in rated_items else ("description", "rate", "hsn_code")
		)
		for fieldname in defaults:
			df = row.meta.get_field(fieldname)
			if df and not row.get(fieldname):
				row.set(fieldname, row.cast(item.get(fieldname), df))
		row.rate = field_rounded(row, "rate", row.rate)
		row.amount = gross_amount(row) - item_discount(row)
	return rounded(sum((as_decimal(row.amount) for row in rows), as_decimal(0)))


def gross_amount(row):
	"""A stock row's amount before its discount."""
	return rounded(as_decimal(row.rate) * as_decimal(row.quantity))


def item_discount(row):
	"""A stock row's discount, signed like its quantity: its percentage of the row's amount before the
	discount, else its fixed amount."""
	gross = gross_amount(row)
	percent = as_decimal(row.get("item_discount_percent"))
	discount = abs(gross) * percent / 100 if percent else as_decimal(row.get("item_discount_amount"))
	return rounded(-discount if gross < 0 else discount)


def net_rate(row):
	"""A stock row's rate net of its discount, which the stock it brings in is worth: its amount per unit, to
	the rate's precision, which its stock ledger entry keeps."""
	if not item_discount(row):
		return as_decimal(row.rate)
	return field_rounded(row, "rate", as_decimal(row.amount) / as_decimal(row.quantity))


def validate_item_discounts(rows):
	"""A discount takes at most the row's amount, as an invoice's does."""
	for row in rows:
		gross = abs(gross_amount(row))
		if not 0 <= as_decimal(row.item_discount_percent) <= 100:
			frappe.throw(_("Item discount percent must be between 0 and 100."))
		if not 0 <= as_decimal(row.item_discount_amount) <= gross:
			frappe.throw(_("Item discount amount cannot exceed the row amount."))


def start_row_quantities(rows):
	"""A row without either quantity moves one of its unit, as a new row in /books starts."""
	for row in rows:
		if not row.quantity and not row.transfer_quantity:
			row.quantity = 1


def fill_serial_numbers(rows, location=None):
	"""Give serialised rows without serial numbers the earliest received ones in stock at their location, else at `location`."""
	serialised = _items_with("has_serial_number", {row.item for row in rows if not row.serial_number})
	taken = set(_all_serial_numbers(rows))
	for row in rows:
		row_location = row.get("location") or location
		if row.item in serialised and row_location and not row.serial_number:
			count = int(abs(as_decimal(row.quantity)))
			picked = available_serial_numbers(row.item, row_location, count, exclude=taken)
			taken.update(picked)
			row.serial_number = "\n".join(picked) or None


def available_serial_numbers(item, location, count, exclude=()):
	"""Return up to `count` of the item's serial numbers in stock at the location, earliest received first."""
	if count <= 0:
		return []
	sle = frappe.qb.DocType(LEDGER)
	in_stock = (
		frappe.qb.from_(sle)
		.select(sle.serial_number)
		.where((sle.item == item) & (sle.location == location) & sle.serial_number.isnotnull())
		.groupby(sle.serial_number)
		.having(Sum(sle.quantity) > 0)
		.orderby(Min(sle.date))
		.orderby(sle.serial_number)
		.limit(count + len(exclude))
	).run(pluck=True)
	return [serial_number for serial_number in in_stock if serial_number not in exclude][:count]


def insufficient_stock_message(item, location, batch, available, required):
	location_text = " " + _("in {0}").format(location) if location else ""
	batch_text = " " + _("for batch {0}").format(batch) if batch else ""
	return _("Insufficient stock for {0}{1}{2}. Available: {3}; required: {4}.").format(
		item, location_text, batch_text, format_quantity(available), format_quantity(required)
	)


def format_quantity(value):
	"""A quantity as /books shows it in messages: 4, not 4.000."""
	return f"{as_decimal(value).normalize():f}"


def parse_serial_numbers(value):
	if not value:
		return []
	return [line.strip() for line in str(value).replace(",", "\n").splitlines() if line.strip()]


def _validate_row(transfer):
	if not transfer.get("item"):
		frappe.throw(_("Every stock row requires an item."))
	if as_decimal(transfer.get("quantity")) <= 0:
		frappe.throw(_("Quantity must be greater than zero."))
	if as_decimal(transfer.get("rate")) < 0:
		frappe.throw(_("Stock rate cannot be negative."))
	if not transfer.get("from_location") and not transfer.get("to_location"):
		frappe.throw(_("Set a source or destination location."))


def _validate_tracked_items(transfers):
	items = _item_settings(transfers)
	untracked = sorted({row["item"] for row in transfers if not items[row["item"]].track_item})
	if untracked:
		frappe.throw(_("Item {0} does not track stock.").format(", ".join(untracked)))


def _validate_batch(transfer, item, batch_items):
	batch = transfer.get("batch")
	if item.has_batch and not batch:
		frappe.throw(_("Please select a batch first"))
	if batch and not item.has_batch:
		frappe.throw(_("Item {0} does not use batches.").format(transfer["item"]))
	if batch and batch_items.get(batch) != transfer["item"]:
		frappe.throw(_("Batch {0} belongs to another item.").format(batch))


def _validate_serial_numbers(transfers):
	items = _item_settings(transfers)
	serial_items = _items_of("Books Serial Number", _all_serial_numbers(transfers))
	for transfer in transfers:
		_validate_row_serial_numbers(transfer, items[transfer["item"]], serial_items)
	_validate_unique_serial_numbers(transfers)


def _validate_row_serial_numbers(transfer, item, serial_items):
	serial_numbers = parse_serial_numbers(transfer.get("serial_number"))
	if serial_numbers and not item.has_serial_number:
		frappe.throw(_("Item {0} does not use serial numbers.").format(transfer["item"]))
	quantity = abs(as_decimal(transfer["quantity"]))
	if item.has_serial_number and len(serial_numbers) != quantity:
		frappe.throw(
			_("Need {0} Serial Numbers for Item {1}. You have provided {2}").format(
				format_quantity(quantity), transfer["item"], len(serial_numbers)
			)
		)
	for serial_number in serial_numbers:
		if serial_items.get(serial_number, transfer["item"]) != transfer["item"]:
			frappe.throw(_("Serial number {0} belongs to another item.").format(serial_number))


def _validate_unique_serial_numbers(transfers):
	counts = Counter(_all_serial_numbers(transfers))
	repeated = sorted(serial_number for serial_number, count in counts.items() if count > 1)
	if repeated:
		frappe.throw(_("Serial number {0} is listed more than once.").format(", ".join(repeated)))


def _validate_quantities_available(outgoing, date):
	required = defaultdict(as_decimal)
	for transfer in outgoing:
		key = (transfer["item"], transfer["from_location"], transfer.get("batch") or "")
		required[key] += abs(as_decimal(transfer["quantity"]))
	available = _available_quantities(required, date)
	for (item, location, batch), quantity in required.items():
		if available[item, location, batch] < quantity:
			frappe.throw(
				insufficient_stock_message(item, location, batch, available[item, location, batch], quantity)
			)


def _available_quantities(keys, date):
	"""Return each key's stock at the date, capped by the lowest balance of its later entries.

	A posting reads them with locking reads, which see what other postings committed after this request's
	first read: a posting holds its items' locks, and a plain read keeps the older snapshot.
	"""
	available = defaultdict(as_decimal)
	if not keys:
		return available
	for key, quantities in _key_values(keys, "quantity", ["<=", date]).items():
		available[key] = sum(quantities, as_decimal(0))
	for key, balances in _key_values(keys, "balance_quantity", [">", date]).items():
		available[key] = min(available[key], min(balances))
	return available


def _key_values(keys, field, date):
	"""Lock the entries of the keys' items and locations at the date and map each (item, location, batch) key to
	their values of the field; PostgreSQL refuses a grouped locking read."""
	rows = frappe.db.get_values(
		LEDGER,
		{
			"item": ["in", sorted({key[0] for key in keys})],
			"location": ["in", sorted({key[1] for key in keys})],
			"date": date,
		},
		["item", "location", "batch", field],
		order_by=None,
		for_update=True,
	)
	values = defaultdict(list)
	for item, location, batch, value in rows:
		values[item, location, batch or ""].append(as_decimal(value))
	return values


def _entry_below_zero(keys, date):
	"""Return the first ledger entry of the (item, location, batch) keys, at or after the date, whose balance is
	below zero. A cancel reads it under its items' locks, with a locking read to see the postings before it."""
	if not keys:
		return None
	entries = frappe.db.get_values(
		LEDGER,
		{
			"item": ["in", sorted({key[0] for key in keys})],
			"location": ["in", sorted({key[1] for key in keys})],
			"date": [">=", date],
			"balance_quantity": ["<", 0],
		},
		["item", "location", "batch", "reference_name"],
		as_dict=True,
		order_by="date asc, name asc",
		for_update=True,
	)
	return next((entry for entry in entries if (entry.item, entry.location, entry.batch or "") in keys), None)


def _serial_entry_below_zero(serial_numbers, date):
	"""Return the first ledger entry of the (item, serial number) pairs, at or after the date, that takes a
	serial number out of a location it is not in, in ledger order. A cancel reads them as `_entry_below_zero`
	does."""
	if not serial_numbers:
		return None
	entries = frappe.db.get_values(
		LEDGER,
		{
			"item": ["in", sorted({key[0] for key in serial_numbers})],
			"serial_number": ["in", sorted({key[1] for key in serial_numbers})],
		},
		["item", "location", "serial_number", "quantity", "date", "reference_name"],
		as_dict=True,
		order_by="date asc, name asc",
		for_update=True,
	)
	date = get_datetime(date)
	balances = defaultdict(as_decimal)
	for entry in entries:
		key = (entry.item, entry.location, entry.serial_number)
		balances[key] += as_decimal(entry.quantity)
		if balances[key] < 0 and get_datetime(entry.date) >= date:
			return entry
	return None


def _validate_serial_numbers_available(outgoing, date):
	wanted = [
		(transfer["item"], transfer["from_location"], serial_number)
		for transfer in outgoing
		for serial_number in parse_serial_numbers(transfer.get("serial_number"))
	]
	if not wanted:
		return
	available = _serial_numbers_available(wanted, get_datetime(date))
	for key in wanted:
		if available.get(key, 0) < 1:
			frappe.throw(_("Serial number {0} is not available at the source.").format(key[2]))


def _serial_numbers_available(wanted, date):
	"""Map each wanted (item, location, serial number) to its stock at the date, capped by its lowest later
	balance."""
	sle = frappe.qb.DocType(LEDGER)
	entries = (
		_serial_entries(sle, {key[0] for key in wanted}, {key[2] for key in wanted})
		.select(sle.item, sle.location, sle.serial_number, sle.quantity, sle.date)
		.orderby(sle.date)
		.orderby(sle.name)
	).run()
	balances = defaultdict(as_decimal)
	available = {}
	for item, location, serial_number, quantity, posted in entries:
		key = (item, location, serial_number)
		balances[key] += as_decimal(quantity)
		if posted <= date:
			available[key] = balances[key]
		else:
			available[key] = min(available.get(key, as_decimal(0)), balances[key])
	return available


def _validate_serial_numbers_not_in_stock(incoming, date, cancelled):
	"""Reject incoming serial numbers that are already in stock, or that move after the date, as ERPNext refuses
	them: a back-dated receipt would hold one serial number twice until its later movement.

	A cancel, `cancelled` being its (doctype, name), takes them back in at its own ledger position instead.
	"""
	serial_numbers = sorted(set(_all_serial_numbers(incoming)))
	if not serial_numbers:
		return
	sle = frappe.qb.DocType(LEDGER)
	items = {row["item"] for row in incoming}
	entries = (
		_serial_entries(sle, items, serial_numbers)
		.select(sle.serial_number, sle.quantity, sle.date, sle.reference_type, sle.reference_name)
		.orderby(sle.date)
		.orderby(sle.name)
	).run(as_dict=True)
	balances = defaultdict(as_decimal)
	last_entries = {}
	for entry in entries:
		balances[entry.serial_number] += as_decimal(entry.quantity)
		last_entries[entry.serial_number] = entry
	later = sorted(
		serial_number for serial_number, entry in last_entries.items() if _moves_after(entry, date, cancelled)
	)
	if later:
		frappe.throw(_("Serial number {0} has later transactions.").format(", ".join(later)))
	in_stock = sorted(serial_number for serial_number, balance in balances.items() if balance > 0)
	if in_stock:
		frappe.throw(_("Serial number {0} is already in stock.").format(", ".join(in_stock)))


def _moves_after(entry, date, cancelled):
	"""Whether a serial number's last entry comes after the posting: after the date, or after the cancelled
	transaction's own entry, which may share its date."""
	if cancelled:
		return (entry.reference_type, entry.reference_name) != cancelled
	return get_datetime(entry.date) > date


def _serial_entries(sle, items, serial_numbers):
	"""Lock and select the items' ledger entries of the serial numbers, as a posting reads them; a locking read
	sees the postings committed after this request's first read."""
	return (
		frappe.qb.from_(sle)
		.where(sle.item.isin(sorted(items)) & sle.serial_number.isin(sorted(serial_numbers)))
		.for_update()
	)


def _all_serial_numbers(transfers):
	return [
		serial_number
		for transfer in transfers
		for serial_number in parse_serial_numbers(transfer.get("serial_number"))
	]


def _lock_items(transfers):
	frappe.db.get_values(
		"Books Item",
		{"name": ["in", sorted({transfer["item"] for transfer in transfers})]},
		"name",
		order_by="name asc",
		for_update=True,
	)


def _item_settings(transfers):
	rows = frappe.get_all(
		"Books Item",
		filters={"name": ["in", sorted({transfer["item"] for transfer in transfers})]},
		fields=["name", "track_item", "has_batch", "has_serial_number"],
	)
	return {row.name: row for row in rows}


def _item_defaults(rows):
	names = sorted({row.item for row in rows if row.item})
	if not names:
		return {}
	items = frappe.get_all(
		"Books Item", filters={"name": ["in", names]}, fields=["name", "description", "rate", "hsn_code"]
	)
	return {item.name: item for item in items}


def _items_with(flag, names):
	"""Return the named items that have the flag, such as has_batch, set."""
	if not names:
		return set()
	return set(frappe.get_all("Books Item", filters={"name": ["in", sorted(names)], flag: 1}, pluck="name"))


def _item_series(names):
	"""Map the named items that name their serial numbers from a series to its pattern."""
	if not names:
		return {}
	rows = frappe.get_all(
		"Books Item",
		filters={
			"name": ["in", sorted(names)],
			"has_serial_number": 1,
			"serial_number_series": ["is", "set"],
		},
		fields=["name", "serial_number_series"],
	)
	return {
		row.name: series_pattern(row.serial_number_series.strip(), ITEM_SERIES_DIGITS)
		for row in rows
		if row.serial_number_series.strip()
	}


def _items_of(doctype, names):
	"""Map the given batches or serial numbers to their items."""
	names = sorted(set(filter(None, names)))
	if not names:
		return {}
	return dict(
		frappe.get_all(doctype, filters={"name": ["in", names]}, fields=["name", "item"], as_list=True)
	)
