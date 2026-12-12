import frappe


def execute():
	"""Indian addresses take the official spelling of Chhattisgarh, which their GST state matches."""
	frappe.db.set_value(
		"Address",
		{"country": "India", "state": "Chattisgarh"},
		"state",
		"Chhattisgarh",
		update_modified=False,
	)
