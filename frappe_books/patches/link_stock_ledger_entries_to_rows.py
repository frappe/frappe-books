import frappe
from frappe.query_builder import Criterion
from frappe.query_builder.functions import Coalesce, Count, Max
from frappe.query_builder.terms import SubQuery

# Each stock document's rows and the row fields that hold the warehouses its entries move.
ROW_WAREHOUSES = {
	"Books Delivery Note": ("Books Delivery Note Item", ["warehouse"]),
	"Books Purchase Receipt": ("Books Purchase Receipt Item", ["warehouse"]),
	"Books Stock Entry": ("Books Stock Entry Detail", ["s_warehouse", "t_warehouse"]),
}


def execute():
	"""Give each stock ledger entry saved before entries named their rows the row it came from, where its
	document has only one row of its item, warehouse and batch. Other entries stay on item-level rates."""
	for voucher_type, (row_doctype, warehouse_fields) in ROW_WAREHOUSES.items():
		link_entries(voucher_type, frappe.qb.DocType(row_doctype), warehouse_fields)


def link_entries(voucher_type, row, warehouse_fields):
	entry = frappe.qb.DocType("Books Stock Ledger Entry")
	matching_rows = frappe.qb.from_(row).where(
		(row.parent == entry.voucher_no)
		& (row.item_code == entry.item_code)
		& (Coalesce(row.batch_no, "") == Coalesce(entry.batch_no, ""))
		& Criterion.any(row[field] == entry.warehouse for field in warehouse_fields)
	)
	(
		frappe.qb.update(entry)
		.set(entry.voucher_detail_no, SubQuery(matching_rows.select(Max(row.name))))
		.where(entry.voucher_type == voucher_type)
		.where(Coalesce(entry.voucher_detail_no, "") == "")
		.where(SubQuery(matching_rows.select(Count("*"))) == 1)
	).run()
