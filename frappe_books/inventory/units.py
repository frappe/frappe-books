from collections import defaultdict

import frappe
from frappe import _
from frappe.utils import flt

from frappe_books.accounting.money import as_decimal, field_rounded


def populate_units(rows, source_field=None, source_rows=None):
	"""Set each row's stock unit, transfer unit and conversion factor from its item, and its quantities.

	A missing quantity is derived from the other. When both are set, a row in the stock unit keeps its
	quantity and a row in another unit converts its transfer quantity. A row linked by `source_field` to one
	of `source_rows`, the rows by name it was made from, takes that row's conversion factor while it keeps its
	item and transfer unit, as ERPNext maps it. Quantities in a whole-number unit must be whole.
	"""
	items = item_units({row.item for row in rows if row.item})
	source_rows = source_rows or {}
	for row in rows:
		if row.item in items:
			source_row = source_rows.get(row.get(source_field)) if source_field else None
			_populate_row_units(row, *items[row.item], source_row)
	validate_whole_quantities(rows)


def validate_whole_quantities(rows):
	whole_units = _whole_units({unit for row in rows for unit in (row.unit, row.transfer_unit) if unit})
	for row in rows:
		for fieldname, unit in (("quantity", row.unit), ("transfer_quantity", row.transfer_unit)):
			if unit in whole_units and not flt(row.get(fieldname)).is_integer():
				frappe.throw(
					_("{0} of {1} must be a whole number of {2}.").format(
						_(row.meta.get_label(fieldname)), row.item, unit
					)
				)


def _populate_row_units(row, unit, factors, source_row):
	row.unit = unit
	row.transfer_unit = row.transfer_unit or unit
	row.unit_conversion_factor = factor = _conversion_factor(row, factors, source_row)
	if row.quantity and (row.transfer_unit == unit or not row.transfer_quantity or _follows_quantity(row)):
		row.quantity = field_rounded(row, "quantity", row.quantity)
		row.transfer_quantity = flt(as_decimal(row.quantity) / factor, row.precision("transfer_quantity"))
	else:
		row.transfer_quantity = field_rounded(row, "transfer_quantity", row.transfer_quantity)
		row.quantity = flt(as_decimal(row.transfer_quantity) * factor, row.precision("quantity"))


def _follows_quantity(row):
	"""Whether the row's transfer quantity is its quantity converted and rounded, as a mapped row's is once
	filled; the quantity then stays, so rounding the transfer quantity loses none of it."""
	converted = as_decimal(row.quantity) / as_decimal(row.unit_conversion_factor)
	return field_rounded(row, "transfer_quantity", converted) == as_decimal(row.transfer_quantity)


def _conversion_factor(row, factors, source_row):
	if row.transfer_unit == row.unit:
		return 1
	if source_row and (source_row.item, source_row.transfer_unit) == (row.item, row.transfer_unit):
		return as_decimal(source_row.unit_conversion_factor)
	if row.transfer_unit not in factors:
		frappe.throw(
			_("Transfer Unit {0} is not applicable for Item {1}").format(row.transfer_unit, row.item)
		)
	return as_decimal(factors[row.transfer_unit])


def validate_source_unit(row, source_row, source_name):
	"""A row made from another row has its item, transfer unit and conversion factor, as ERPNext compares them."""
	precision = row.precision("unit_conversion_factor")
	if _unit(row, precision) != _unit(source_row, precision):
		frappe.throw(
			_("Row #{0}: {1} must have the item and unit of its row in {2}.").format(
				row.idx, row.item, source_name
			)
		)


def _unit(row, precision):
	"""A row's item, transfer unit and conversion factor at the precision."""
	return (row.item, row.transfer_unit, flt(row.unit_conversion_factor, precision))


def item_units(names):
	"""Map each item to its stock unit and the conversion factors of its other units."""
	if not names:
		return {}
	factors = defaultdict(dict)
	for row in frappe.get_all(
		"Books Uom Conversion Item",
		filters={"parenttype": "Books Item", "parent": ["in", sorted(names)]},
		fields=["parent", "uom", "conversion_factor"],
	):
		factors[row.parent][row.uom] = row.conversion_factor
	items = frappe.get_all("Books Item", filters={"name": ["in", sorted(names)]}, fields=["name", "unit"])
	return {item.name: (item.unit, factors[item.name]) for item in items}


def _whole_units(units):
	if not units:
		return set()
	return set(
		frappe.get_all("Books Uom", filters={"name": ["in", sorted(units)], "is_whole": 1}, pluck="name")
	)
