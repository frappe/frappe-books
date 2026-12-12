"""The item a scanned or typed code names, scale barcodes included."""

import frappe
from frappe.query_builder.functions import Lower
from frappe.utils import cint

ITEM = "Books Item"
BARCODE = "Books Item Barcode"


@frappe.whitelist(methods=["POST"])
def scan_barcode(code: str) -> dict:
	"""Return the item a code names and the quantity to add: one, or a scale barcode's weight in the stock
	unit. Empty when no item the user can read has the code."""
	frappe.has_permission(ITEM, "read", throw=True)
	code = code.strip()
	if not code:
		return {}
	weighed = _parse_scale_barcode(code)
	if weighed and (item := _newest_item(_items_with_barcode(weighed.item_code))):
		return {
			"item_code": item.name,
			"qty": _weight_in(item.stock_uom, weighed.weight),
			"is_stock_quantity": 1,
		}
	# A barcode wins over an item code, as an item may be named like another item's barcode.
	if item := _newest_item(_items_with_barcode(code)) or _newest_item(_items_named(code)):
		return {"item_code": item.name, "qty": 1, "is_stock_quantity": 0}
	return {}


def _parse_scale_barcode(code):
	"""Split a scale barcode, as POS Settings lay it out: prefix, item code, then weight in grams."""
	settings = frappe.get_single("Books POS Settings")
	if not settings.weight_enabled_barcode:
		return None
	prefix = str(settings.check_digits or "")
	code_end = len(prefix) + cint(settings.item_code_digits)
	weight = code[code_end:]
	length = code_end + cint(settings.item_weight_digits)
	if not code.startswith(prefix) or len(code) != length or not weight.isdigit():
		return None
	return frappe._dict(item_code=code[len(prefix) : code_end], weight=int(weight))


def _weight_in(stock_uom, grams):
	"""A weight in grams, in kilograms for an item stocked in kg."""
	return grams / 1000 if (stock_uom or "").lower() == "kg" else grams


def _items_with_barcode(code):
	barcode = frappe.qb.DocType(BARCODE)
	return _matches(barcode, barcode.parent, barcode.barcode, code, barcode.parenttype == ITEM)


def _items_named(code):
	item = frappe.qb.DocType(ITEM)
	return _matches(item, item.name, item.name, code)


def _matches(table, select, field, code, *conditions):
	"""The `select` values of rows whose `field` is the code in any case. Each database compares case
	differently, and MariaDB can also ignore accents, so the final comparison is exact."""
	code = code.lower()
	query = frappe.qb.from_(table).select(select, field).where(Lower(field) == code)
	for condition in conditions:
		query = query.where(condition)
	return [value for value, matched in query.run() if matched.lower() == code]


def _newest_item(names):
	"""The newest of the items that the user can read, as a code names one item."""
	if not names:
		return None
	items = frappe.get_list(
		ITEM,
		filters={"name": ["in", names]},
		fields=["name", "stock_uom"],
		order_by="creation desc",
		limit=1,
	)
	return items[0] if items else None
