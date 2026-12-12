"""Serial numbers: how rows list them, the checks on them, and which ones the stock ledger holds."""

from collections import Counter, defaultdict

import frappe
from frappe import _
from frappe.model.naming import NamingSeries, parse_naming_series
from frappe.query_builder.functions import Min, Sum
from frappe.utils import get_datetime

from frappe_books.accounting.money import as_decimal, plain_number
from frappe_books.inventory.stock_levels import LEDGER
from frappe_books.inventory.units import stock_qty_field
from frappe_books.series import new_item_names


def parse_serial_numbers(value):
	"""The serial numbers a row's field lists, one per line or comma separated."""
	if not value:
		return []
	return [line.strip() for line in str(value).replace(",", "\n").splitlines() if line.strip()]


def format_serial_numbers(serial_numbers):
	"""A row's serial number field: one per line, empty when there are none."""
	return "\n".join(serial_numbers) or None


def serial_numbers_in(rows):
	"""The set of serial numbers the rows list."""
	return set(_all_serial_numbers(rows))


def serial_number_count(value):
	"""How many serial numbers a row's field lists."""
	return len(parse_serial_numbers(value))


def validate_row_serial_numbers(rows):
	"""Check each row lists serial numbers exactly when its item uses them: of its item, one per stock unit,
	and none twice across the rows."""
	serialised = _serialised_items({row["item_code"] for row in rows})
	serial_items = _serial_number_items(_all_serial_numbers(rows))
	for row in rows:
		_validate_row(row, row["item_code"] in serialised, serial_items)
	_validate_unique(rows)


def validate_listed_serial_numbers(rows):
	"""Check the serial numbers rows list: of their item, one per stock unit, none twice. Rows without any pass."""
	listed = [
		{"item_code": row.item_code, "serial_no": row.serial_no, "stock_qty": row.stock_qty}
		for row in rows
		if row.item_code and row.serial_no
	]
	if listed:
		validate_row_serial_numbers(listed)


def validate_serial_numbers_not_gone(rows):
	"""Reject serial numbers that already left stock: delivered or consumed."""
	serial_numbers = sorted(serial_numbers_in(rows))
	if not serial_numbers:
		return
	gone = frappe.get_all(
		"Books Serial No",
		filters={"name": ["in", serial_numbers], "status": ["in", ["Delivered", "Consumed"]]},
		pluck="name",
	)
	if gone:
		frappe.throw(_("Serial number {0} has already left stock.").format(", ".join(sorted(gone))))


def create_series_serial_numbers(rows):
	"""Keep the serial numbers of rows of items with a serial number series in step with their quantity: add the
	missing ones from the series, and drop the last ones past the quantity that the series made.

	The serial numbers themselves are created when the stock arrives, on submit.
	"""
	series = _item_series({row.item_code for row in rows if row.item_code})
	for row in rows:
		if row.item_code not in series:
			continue
		serial_numbers = parse_serial_numbers(row.serial_no)
		quantity = int(abs(as_decimal(row.get(stock_qty_field(row)))))
		if len(serial_numbers) < quantity:
			added = new_item_names("Books Serial No", row.item_code, quantity - len(serial_numbers))
			row.serial_no = format_serial_numbers(serial_numbers + added)
		elif len(serial_numbers) > quantity:
			row.serial_no = format_serial_numbers(
				_drop_series_names(serial_numbers, quantity, series[row.item_code])
			)


def _drop_series_names(serial_numbers, quantity, pattern):
	"""Drop serial numbers past the quantity from the end while the series made them for a draft: named from it
	with a number it gave out, and not created yet. Others stay, for the quantity check to refuse."""
	past = serial_numbers[quantity:]
	existing = set(frappe.get_all("Books Serial No", filters={"name": ["in", past]}, pluck="name"))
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


def fill_serial_numbers(rows, warehouse=None):
	"""Give serialised rows without serial numbers the earliest received ones in stock at their warehouse, else at `warehouse`."""
	serialised = _serialised_items({row.item_code for row in rows if not row.serial_no})
	taken = serial_numbers_in(rows)
	groups = defaultdict(list)
	for row in rows:
		row_warehouse = row.get("warehouse") or warehouse
		if row.item_code in serialised and row_warehouse and not row.serial_no:
			groups[row.item_code, row_warehouse].append(row)
	for (item, location), group in groups.items():
		counts = [int(abs(as_decimal(row.stock_qty))) for row in group]
		picked = available_serial_numbers(item, location, sum(counts), exclude=taken)
		taken.update(picked)
		for row, count in zip(group, counts, strict=True):
			row.serial_no = format_serial_numbers(picked[:count])
			picked = picked[count:]


def available_serial_numbers(item, warehouse, count, exclude=()):
	"""Return up to `count` of the item's serial numbers in stock at the warehouse, earliest received first."""
	if count <= 0:
		return []
	sle = frappe.qb.DocType(LEDGER)
	in_stock = (
		frappe.qb.from_(sle)
		.select(sle.serial_no)
		.where((sle.item_code == item) & (sle.warehouse == warehouse) & sle.serial_no.isnotnull())
		.groupby(sle.serial_no)
		.having(Sum(sle.actual_qty) > 0)
		.orderby(Min(sle.posting_datetime))
		.orderby(sle.serial_no)
		.limit(count + len(exclude))
	).run(pluck=True)
	return [serial_number for serial_number in in_stock if serial_number not in exclude][:count]


def validate_serial_numbers_available(outgoing, date):
	"""Check the outgoing rows' serial numbers are in stock at their source at the date, and stay there."""
	wanted = [
		(row["item_code"], row["s_warehouse"], serial_number)
		for row in outgoing
		for serial_number in parse_serial_numbers(row.get("serial_no"))
	]
	if not wanted:
		return
	available = _serial_numbers_available(wanted, date)
	for key in wanted:
		if available.get(key, 0) < 1:
			frappe.throw(_("Serial number {0} is not available at the source.").format(key[2]))


def validate_serial_numbers_not_in_stock(incoming, date, cancelled=None):
	"""Reject incoming serial numbers that are already in stock, or that move after the date, as ERPNext refuses
	them: a back-dated receipt would hold one serial number twice until its later movement.

	A cancel, `cancelled` being its (doctype, name), takes them back in at its own ledger position instead.
	"""
	serial_numbers = sorted(serial_numbers_in(incoming))
	if not serial_numbers:
		return
	sle = frappe.qb.DocType(LEDGER)
	items = {row["item_code"] for row in incoming}
	entries = (
		_serial_entries(sle, items, serial_numbers)
		.select(sle.serial_no, sle.actual_qty, sle.posting_datetime, sle.voucher_type, sle.voucher_no)
		.orderby(sle.posting_datetime)
		.orderby(sle.name)
	).run(as_dict=True)
	balances = defaultdict(as_decimal)
	last_entries = {}
	for entry in entries:
		balances[entry.serial_no] += as_decimal(entry.actual_qty)
		last_entries[entry.serial_no] = entry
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
		return (entry.voucher_type, entry.voucher_no) != cancelled
	return get_datetime(entry.posting_datetime) > date


def _serial_numbers_available(wanted, date):
	"""Map each wanted (item, warehouse, serial number) to its stock at the date, capped by its lowest later
	balance."""
	sle = frappe.qb.DocType(LEDGER)
	entries = (
		_serial_entries(sle, {key[0] for key in wanted}, {key[2] for key in wanted})
		.select(sle.item_code, sle.warehouse, sle.serial_no, sle.actual_qty, sle.posting_datetime)
		.orderby(sle.posting_datetime)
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


def _serial_entries(sle, items, serial_numbers):
	"""Lock and select the items' ledger entries of the serial numbers, as a posting reads them; a locking read
	sees the postings committed after this request's first read."""
	return (
		frappe.qb.from_(sle)
		.where(sle.item_code.isin(sorted(items)) & sle.serial_no.isin(sorted(serial_numbers)))
		.for_update()
	)


def _validate_row(row, serialised, serial_items):
	serial_numbers = parse_serial_numbers(row.get("serial_no"))
	if serial_numbers and not serialised:
		frappe.throw(_("Item {0} does not use serial numbers.").format(row["item_code"]))
	quantity = abs(as_decimal(row["stock_qty"]))
	if serialised and len(serial_numbers) != quantity:
		frappe.throw(
			_("Need {0} Serial Numbers for Item {1}. You have provided {2}").format(
				plain_number(quantity), row["item_code"], len(serial_numbers)
			)
		)
	for serial_number in serial_numbers:
		if serial_items.get(serial_number, row["item_code"]) != row["item_code"]:
			frappe.throw(_("Serial number {0} belongs to another item.").format(serial_number))


def _validate_unique(rows):
	counts = Counter(_all_serial_numbers(rows))
	repeated = sorted(serial_number for serial_number, count in counts.items() if count > 1)
	if repeated:
		frappe.throw(_("Serial number {0} is listed more than once.").format(", ".join(repeated)))


def _all_serial_numbers(rows):
	return [serial_number for row in rows for serial_number in parse_serial_numbers(row.get("serial_no"))]


def _serialised_items(names):
	"""Return the named items that use serial numbers."""
	names = sorted(name for name in names if name)
	if not names:
		return set()
	return set(
		frappe.get_all("Books Item", filters={"name": ["in", names], "has_serial_no": 1}, pluck="name")
	)


def _item_series(names):
	"""Map the named items that name their serial numbers from a series to its pattern."""
	if not names:
		return {}
	return dict(
		frappe.get_all(
			"Books Item",
			filters={"name": ["in", sorted(names)], "has_serial_no": 1, "serial_no_series": ["is", "set"]},
			fields=["name", "serial_no_series"],
			as_list=True,
		)
	)


def _serial_number_items(serial_numbers):
	"""Map the given serial numbers to their items."""
	names = sorted(set(serial_numbers))
	if not names:
		return {}
	return dict(
		frappe.get_all(
			"Books Serial No", filters={"name": ["in", names]}, fields=["name", "item_code"], as_list=True
		)
	)
