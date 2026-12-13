import frappe


def execute():
	"""Indian addresses take the official spelling of Chhattisgarh, which their place of supply matches."""
	frappe.db.set_value(
		"Books Address",
		{"country": "India", "state": "Chattisgarh"},
		{"state": "Chhattisgarh", "pos": "Chhattisgarh"},
		update_modified=False,
	)
