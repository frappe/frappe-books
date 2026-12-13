import frappe


def execute():
	"""Give rule rows saved before they kept it what their rule changed, so a later reset undoes it."""
	rules = frappe.get_all(
		"Books Pricing Rule",
		filters={"discount_type": "Price Discount"},
		fields=["name", "price_discount_type"],
	)
	for rule in rules:
		frappe.db.set_value(
			"Books Pricing Rule Detail",
			{"reference_name": rule.name, "price_discount_type": ("is", "not set")},
			"price_discount_type",
			rule.price_discount_type,
			update_modified=False,
		)
