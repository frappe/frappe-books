from collections import defaultdict
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import get_datetime, get_system_timezone

from frappe_books.accounting.money import RATE_PRECISION, as_decimal, rate_rounded, sum_decimal
from frappe_books.reports.filters import datetime_conditions

DOCTYPE = "Books Stock Ledger Entry"
LEDGER_FIELDS = [
	"date",
	"item",
	"location",
	"batch",
	"serial_number",
	"quantity",
	"balance_quantity",
	"reference_type",
	"reference_name",
]
LEDGER_VALUE_FIELDS = ["rate", "value_change", "balance_value"]
GROUP_FIELDS = ("item", "location", "reference_name")
QUANTITY_SUM = {"SUM": "quantity", "as": "quantity"}
VALUE_SUM = {"SUM": "value_change", "as": "value"}
# A rate per unit shows to the precision it is stored at, as it can be less than the smallest currency unit.
RATE_COLUMN = {"fieldtype": "Currency", "precision": RATE_PRECISION}
# Columns that show what stock is worth
VALUE_COLUMNS = {
	"incoming_rate",
	"valuation_rate",
	"balance_value",
	"value_change",
	"opening_value",
	"incoming_value",
	"outgoing_value",
	"item_balance_value",
	"total_balance_value",
}


def shows_stock_values() -> bool:
	"""Whether the user may see what stock is worth; its value fields are on permlevel 1."""
	return 1 in frappe.get_meta(DOCTYPE).get_permlevel_access()


def get_ledger_columns() -> list[dict]:
	columns = [
		{"fieldname": "index", "label": "#", "fieldtype": "Int", "width": 60},
		{"fieldname": "date", "label": _("Date"), "fieldtype": "Datetime", "width": 150},
		{"fieldname": "item", "label": _("Item"), "fieldtype": "Link", "options": "Books Item"},
		{"fieldname": "location", "label": _("Location"), "fieldtype": "Link", "options": "Books Location"},
		*_tracking_columns(show_serial_numbers=True),
		{"fieldname": "quantity", "label": _("Quantity"), "fieldtype": "Float"},
		{"fieldname": "balance_quantity", "label": _("Balance Qty."), "fieldtype": "Float"},
		{"fieldname": "incoming_rate", "label": _("Incoming rate"), **RATE_COLUMN},
		{"fieldname": "valuation_rate", "label": _("Valuation Rate"), **RATE_COLUMN},
		{"fieldname": "balance_value", "label": _("Balance Value"), "fieldtype": "Currency"},
		{"fieldname": "value_change", "label": _("Value Change"), "fieldtype": "Currency"},
		{"fieldname": "reference_name", "label": _("Ref Name"), "fieldtype": "Data"},
		{"fieldname": "reference_type", "label": _("Ref Type"), "fieldtype": "Data"},
	]
	return _visible_columns(columns)


def get_balance_columns(filters) -> list[dict]:
	columns = [
		{"fieldname": "index", "label": "#", "fieldtype": "Int", "width": 60},
		{"fieldname": "item", "label": _("Item"), "fieldtype": "Link", "options": "Books Item"},
		{"fieldname": "location", "label": _("Location"), "fieldtype": "Link", "options": "Books Location"},
		*_tracking_columns(show_serial_numbers=_shows_serial_numbers(filters)),
		{"fieldname": "balance_quantity", "label": _("Balance Qty."), "fieldtype": "Float"},
		{"fieldname": "balance_value", "label": _("Balance Value"), "fieldtype": "Currency"},
		{"fieldname": "opening_quantity", "label": _("Opening Qty."), "fieldtype": "Float"},
		{"fieldname": "opening_value", "label": _("Opening Value"), "fieldtype": "Currency"},
		{"fieldname": "incoming_quantity", "label": _("In Qty."), "fieldtype": "Float"},
		{"fieldname": "incoming_value", "label": _("In Value"), "fieldtype": "Currency"},
		{"fieldname": "outgoing_quantity", "label": _("Out Qty."), "fieldtype": "Float"},
		{"fieldname": "outgoing_value", "label": _("Out Value"), "fieldtype": "Currency"},
		{"fieldname": "valuation_rate", "label": _("Valuation rate"), **RATE_COLUMN},
	]
	return _visible_columns(columns)


def _tracking_columns(show_serial_numbers):
	settings = frappe.get_cached_doc("Books Inventory Settings")
	columns = []
	if settings.enable_batches:
		columns.append(
			{"fieldname": "batch", "label": _("Batch"), "fieldtype": "Link", "options": "Books Batch"}
		)
	if settings.enable_serial_number and show_serial_numbers:
		columns.append({"fieldname": "serial_number", "label": _("Serial Number"), "fieldtype": "Data"})
	return columns


def _shows_serial_numbers(filters):
	return (
		filters.get("show_serial_numbers")
		and frappe.get_cached_doc("Books Inventory Settings").enable_serial_number
	)


def get_ledger_data(filters) -> list[dict]:
	"""Return stock ledger entries with the FIFO balances stored on each entry."""
	conditions = [
		*_key_conditions(filters),
		*datetime_conditions("date", filters.get("from_date"), filters.get("to_date")),
	]
	if filters.get("reference_type") and filters["reference_type"] != "All":
		conditions.append(["reference_type", "=", filters["reference_type"]])
	for field in ("reference_name", "serial_number"):
		if filters.get(field):
			conditions.append([field, "=", filters[field]])
	direction = "asc" if filters.get("ascending") else "desc"
	fields = [*LEDGER_FIELDS, *_value_fields(LEDGER_VALUE_FIELDS)]
	entries = frappe.get_list(
		DOCTYPE, filters=conditions, fields=fields, order_by=f"date {direction}, name {direction}"
	)
	return _visible_values(_grouped([_ledger_row(entry) for entry in entries], filters.get("group_by")))


def get_balance_data(filters) -> list[dict]:
	"""Return opening, incoming, outgoing and closing stock of each item, location and batch."""
	key_fields = _balance_key_fields()
	conditions = _key_conditions(filters)
	if _shows_serial_numbers(filters):
		key_fields.append("serial_number")
		conditions.append(["serial_number", "is", "set"])
	period = [*conditions, *datetime_conditions("date", filters.get("from_date"), filters.get("to_date"))]
	balances = {}
	if filters.get("from_date"):
		_add_movement(balances, key_fields, [*conditions, ["date", "<", filters["from_date"]]], "opening")
	_add_movement(balances, key_fields, [*period, ["quantity", ">", 0]], "incoming")
	_add_movement(balances, key_fields, [*period, ["quantity", "<", 0]], "outgoing")
	rows = [_balance_row(key, key_fields, movement) for key, movement in sorted(balances.items())]
	rows = [row for row in rows if _matches_serial_filter(row, filters.get("serial_number_filter"))]
	return _visible_values(_numbered(_with_totals(rows)))


def _balance_key_fields():
	"""Item and location, and batch while batches are on, as the columns show them."""
	if frappe.get_cached_doc("Books Inventory Settings").enable_batches:
		return ["item", "location", "batch"]
	return ["item", "location"]


def _with_totals(rows):
	"""Give each row its item's balance, and the balance value of all rows, which no column shows.

	A phone lists the rows under their item with these totals; items differ in unit, so only values add up
	across them.
	"""
	items = defaultdict(lambda: [as_decimal(0), as_decimal(0)])
	for row in rows:
		items[row["item"]][0] += row["balance_quantity"]
		items[row["item"]][1] += row["balance_value"]
	total_value = sum_decimal(row["balance_value"] for row in rows)
	for row in rows:
		quantity, value = items[row["item"]]
		row.update(item_balance_quantity=quantity, item_balance_value=value, total_balance_value=total_value)
	return rows


def _grouped(rows, group_by):
	"""Number the rows and, when grouped, keep each group together with a blank row between groups."""
	if group_by not in GROUP_FIELDS:
		return _numbered(rows)
	groups = {}
	for row in rows:
		groups.setdefault(row[group_by], []).append(row)
	grouped = []
	for group in groups.values():
		grouped += [*group, {}]
	_numbered([row for row in grouped if row])
	return grouped[:-1]


def _numbered(rows):
	for index, row in enumerate(rows, 1):
		row["index"] = index
	return rows


def _key_conditions(filters):
	return [[field, "=", filters[field]] for field in ("item", "location", "batch") if filters.get(field)]


def _ledger_row(entry):
	quantity = as_decimal(entry.quantity)
	return {
		"date": _system_time(entry.date),
		"item": entry.item,
		"location": entry.location,
		"batch": entry.batch or "",
		"serial_number": entry.serial_number or "",
		"quantity": quantity,
		"balance_quantity": as_decimal(entry.balance_quantity),
		# Stock in shows its own rate, and stock out the FIFO rate it left at.
		"incoming_rate": as_decimal(entry.rate),
		"valuation_rate": _valuation_rate(entry.balance_value, entry.balance_quantity),
		"balance_value": as_decimal(entry.balance_value),
		"value_change": as_decimal(entry.value_change),
		"reference_name": entry.reference_name,
		"reference_type": entry.reference_type,
	}


def _system_time(value):
	"""An entry's time with the system time zone, which /books shows in the browser's."""
	return get_datetime(value).replace(tzinfo=ZoneInfo(get_system_timezone())).isoformat()


def _add_movement(balances, key_fields, conditions, column):
	group_by = ", ".join(key_fields)
	fields = [*key_fields, QUANTITY_SUM, *_value_fields([VALUE_SUM])]
	rows = frappe.get_list(DOCTYPE, filters=conditions, fields=fields, group_by=group_by, order_by=group_by)
	for row in rows:
		key = tuple(row[field] or "" for field in key_fields)
		balances.setdefault(key, {})[column] = (as_decimal(row.quantity), as_decimal(row.value))


def _balance_row(key, key_fields, movement):
	zero = (as_decimal(0), as_decimal(0))
	opening, incoming, outgoing = (
		movement.get(column, zero) for column in ("opening", "incoming", "outgoing")
	)
	balance_quantity = opening[0] + incoming[0] + outgoing[0]
	balance_value = opening[1] + incoming[1] + outgoing[1]
	return {
		**dict(zip(key_fields, key, strict=True)),
		"balance_quantity": balance_quantity,
		"balance_value": balance_value,
		"opening_quantity": opening[0],
		"opening_value": opening[1],
		"incoming_quantity": incoming[0],
		"incoming_value": incoming[1],
		"outgoing_quantity": -outgoing[0],
		"outgoing_value": -outgoing[1],
		"valuation_rate": _valuation_rate(balance_value, balance_quantity),
	}


def _matches_serial_filter(row, serial_filter):
	if serial_filter == "In stock":
		return row["balance_quantity"] > 0
	if serial_filter == "Out stock":
		return row["balance_quantity"] <= 0
	return True


def _valuation_rate(value, quantity):
	quantity = as_decimal(quantity)
	return rate_rounded(as_decimal(value) / quantity) if quantity else as_decimal(0)


def _value_fields(fields):
	return fields if shows_stock_values() else []


def _visible_columns(columns):
	if shows_stock_values():
		return columns
	return [column for column in columns if column["fieldname"] not in VALUE_COLUMNS]


def _visible_values(rows):
	if shows_stock_values():
		return rows
	return [{key: value for key, value in row.items() if key not in VALUE_COLUMNS} for row in rows]
