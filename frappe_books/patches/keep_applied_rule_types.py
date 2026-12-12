import frappe


def execute():
	"""Give rule rows saved before they kept it what their rule changed, so a later reset undoes it."""
	rules = frappe.get_all(
		"Books Pricing Rule",
		filters={"price_or_product_discount": "Price"},
		fields=["name", "rate_or_discount"],
	)
	for rule in rules:
		frappe.db.set_value(
			"Books Pricing Rule Detail",
			{"pricing_rule": rule.name, "rate_or_discount": ("is", "not set")},
			"rate_or_discount",
			rule.rate_or_discount,
			update_modified=False,
		)
