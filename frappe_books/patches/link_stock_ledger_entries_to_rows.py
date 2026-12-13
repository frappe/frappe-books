import frappe
from frappe.query_builder import Criterion
from frappe.query_builder.functions import Coalesce, Count, Max
from frappe.query_builder.terms import SubQuery

# Each stock document's rows and the row fields that hold the locations its entries move.
ROW_LOCATIONS = {
	"Books Shipment": ("Books Shipment Item", ["location"]),
	"Books Purchase Receipt": ("Books Purchase Receipt Item", ["location"]),
	"Books Stock Movement": ("Books Stock Movement Item", ["from_location", "to_location"]),
}


def execute():
	"""Give each stock ledger entry saved before entries named their rows the row it came from, where its
	document has only one row of its item, location and batch. Other entries stay on item-level rates."""
	for reference_type, (row_doctype, location_fields) in ROW_LOCATIONS.items():
		link_entries(reference_type, frappe.qb.DocType(row_doctype), location_fields)


def link_entries(reference_type, row, location_fields):
	entry = frappe.qb.DocType("Books Stock Ledger Entry")
	matching_rows = frappe.qb.from_(row).where(
		(row.parent == entry.reference_name)
		& (row.item == entry.item)
		& (Coalesce(row.batch, "") == Coalesce(entry.batch, ""))
		& Criterion.any(row[field] == entry.location for field in location_fields)
	)
	(
		frappe.qb.update(entry)
		.set(entry.reference_row, SubQuery(matching_rows.select(Max(row.name))))
		.where(entry.reference_type == reference_type)
		.where(Coalesce(entry.reference_row, "") == "")
		.where(SubQuery(matching_rows.select(Count("*"))) == 1)
	).run()
