from collections import defaultdict

import frappe

from frappe_books.accounting.returns import RETURN_ROW_FIELD

RETURN_DOCTYPES = (
	"Books Sales Invoice",
	"Books Purchase Invoice",
	"Books Shipment",
	"Books Purchase Receipt",
)


def execute():
	"""Link each row of a return saved before returns linked their rows to the original row it takes back,
	where the original has only one row of its item and batch. Other rows stay on item-level matching."""
	for doctype in RETURN_DOCTYPES:
		link_rows(doctype)


def link_rows(doctype):
	returns = dict(
		frappe.get_all(
			doctype,
			filters={"return_against": ("is", "set")},
			fields=["name", "return_against"],
			as_list=True,
		)
	)
	if not returns:
		return
	item_doctype = frappe.get_meta(doctype).get_field("items").options
	fields = ["name", "parent", "item", "batch"]
	unlinked = frappe.get_all(
		item_doctype,
		filters={"parenttype": doctype, "parent": ["in", list(returns)], RETURN_ROW_FIELD: ("is", "not set")},
		fields=fields,
	)
	originals = defaultdict(list)
	for row in frappe.get_all(
		item_doctype,
		filters={"parenttype": doctype, "parent": ["in", list(set(returns.values()))]},
		fields=fields,
	):
		originals[row.parent, row.item, row.batch or ""].append(row.name)
	links = defaultdict(list)
	for row in unlinked:
		matches = originals[returns[row.parent], row.item, row.batch or ""]
		if len(matches) == 1:
			links[matches[0]].append(row.name)
	for original_row, rows in links.items():
		frappe.db.set_value(
			item_doctype, {"name": ["in", rows]}, RETURN_ROW_FIELD, original_row, update_modified=False
		)
