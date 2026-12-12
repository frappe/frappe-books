import frappe


def execute():
	"""Put leads left at Quotation by a cancelled quote, or since converted, at their status."""
	for name in frappe.get_all("Books Lead", filters={"status": "Quotation"}, pluck="name"):
		frappe.get_doc("Books Lead", name).update_status()
