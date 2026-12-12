from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import flt

from frappe_books.accounting.money import as_decimal, field_rounded

# A row's rates per its unit; a stock entry row's rate is per stock unit.
UNIT_RATE_FIELDS = ("price_list_rate", "rate", "discount_amount")


def stock_qty_field(row) -> str:
	"""The fieldname of a row's quantity in the stock unit: ERPNext's Stock Entry Detail names it `transfer_qty`."""
	return "transfer_qty" if row.get("doctype") == "Books Stock Entry Detail" else "stock_qty"


def populate_units(rows, source_field=None, source_rows=None):
	"""Set each row's stock unit, unit and conversion factor from its item, and its stock quantity.

	A row keeps its quantity in its unit, as ERPNext does, and derives its stock quantity from it;
	a row with only a stock quantity derives its quantity. A row linked by `source_field` to one of
	`source_rows`, the rows by name it was made from, takes that row's conversion factor while it keeps its
	item and unit, as ERPNext maps it. Quantities in a whole-number unit must be whole.
	"""
	items = item_units({row.item_code for row in rows} - {None, ""})
	source_rows = source_rows or {}
	for row in rows:
		if row.item_code in items:
			source_row = source_rows.get(row.get(source_field)) if source_field else None
			_populate_row_units(row, *items[row.item_code], source_row)
	validate_whole_quantities(rows)


def validate_whole_quantities(rows):
	units = {unit for row in rows for unit in (row.stock_uom, row.uom) if unit}
	whole_units = _whole_units(units)
	for row in rows:
		for fieldname, unit in ((stock_qty_field(row), row.stock_uom), ("qty", row.uom)):
			if unit in whole_units and not flt(row.get(fieldname)).is_integer():
				frappe.throw(
					_("{0} of {1} must be a whole number of {2}.").format(
						_(row.meta.get_label(fieldname)), row.item_code, unit
					)
				)


def _populate_row_units(row, unit, factors, source_row):
	row.stock_uom = unit
	row.uom = row.uom or unit
	row.conversion_factor = _conversion_factor(row, factors, source_row)
	stock_qty_fieldname = stock_qty_field(row)
	stock_qty = row.get(stock_qty_fieldname)
	if stock_qty and not row.qty:
		_set_qty_from_stock_qty(row, stock_qty)
	elif not _follows_stock_qty(row, stock_qty):
		row.qty = field_rounded(row, "qty", row.qty) if row.qty else row.qty
		stock_qty = as_decimal(row.qty) * row.conversion_factor
	row.set(stock_qty_fieldname, flt(stock_qty, row.precision(stock_qty_fieldname)))


def _follows_stock_qty(row, stock_qty):
	"""Whether the row's quantity is its stock quantity rounded, as a mapped row's is once filled; the stock
	quantity then stays, so rounding the quantity loses none of it."""
	if not stock_qty:
		return False
	return field_rounded(row, "qty", as_decimal(stock_qty) / row.conversion_factor) == as_decimal(row.qty)


def _set_qty_from_stock_qty(row, stock_qty):
	"""Derive the row's quantity in its unit; one too small for that unit's precision takes the stock unit."""
	row.qty = field_rounded(row, "qty", as_decimal(stock_qty) / row.conversion_factor)
	if not row.qty:
		_use_stock_unit(row)
		row.qty = field_rounded(row, "qty", stock_qty)


def _use_stock_unit(row):
	for fieldname in UNIT_RATE_FIELDS:
		if row.get(fieldname):
			row.set(fieldname, as_decimal(row.get(fieldname)) / row.conversion_factor)
	row.uom = row.stock_uom
	row.conversion_factor = 1


def _conversion_factor(row, factors, source_row):
	if row.uom == row.stock_uom:
		return 1
	if source_row and (source_row.item_code, source_row.uom) == (row.item_code, row.uom):
		return as_decimal(source_row.conversion_factor)
	if row.uom not in factors:
		frappe.throw(_("Transfer Unit {0} is not applicable for Item {1}").format(row.uom, row.item_code))
	return as_decimal(factors[row.uom])


def validate_source_unit(row, source_row, source_name):
	"""A row made from another row has its item, unit and conversion factor, as ERPNext compares them. A
	remainder too small for that unit takes the stock unit instead."""
	precision = row.precision("conversion_factor")
	if _unit(row, precision) != _unit(source_row, precision) and not _is_small_remainder(row, source_row):
		frappe.throw(
			_("Row #{0}: {1} must have the item and unit of its row in {2}.").format(
				row.idx, row.item_code, source_name
			)
		)


def _is_small_remainder(row, source_row):
	"""Whether the row is in the stock unit because its quantity rounds to zero in its source row's unit."""
	if (row.item_code, row.uom, flt(row.conversion_factor)) != (source_row.item_code, row.stock_uom, 1):
		return False
	stock_qty = as_decimal(row.get(stock_qty_field(row)))
	return not field_rounded(row, "qty", stock_qty / as_decimal(source_row.conversion_factor))


def _unit(row, precision):
	"""A row's item, unit and conversion factor at the precision."""
	return (row.item_code, row.uom, flt(row.conversion_factor, precision))


def item_units(names):
	"""Map each item to its stock unit and the conversion factors of its other units."""
	if not names:
		return {}
	factors = defaultdict(dict)
	for row in frappe.get_all(
		"Books UOM Conversion Detail",
		filters={"parenttype": "Books Item", "parent": ["in", sorted(names)]},
		fields=["parent", "uom", "conversion_factor"],
	):
		factors[row.parent][row.uom] = row.conversion_factor
	items = frappe.get_all(
		"Books Item", filters={"name": ["in", sorted(names)]}, fields=["name", "stock_uom"]
	)
	return {item.name: (item.stock_uom, factors[item.name]) for item in items}


def _whole_units(units):
	if not units:
		return set()
	return set(
		frappe.get_all(
			"Books UOM", filters={"name": ["in", sorted(units)], "must_be_whole_number": 1}, pluck="name"
		)
	)
