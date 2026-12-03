import frappe

from frappe_books.accounting.money import as_decimal
from frappe_books.accounting.payment import REFERENCE_DOCTYPES, tax_share


def execute():
	"""Link realised tax rows saved before they kept their invoice, so later payments count them."""
	payments = frappe.get_all(
		"Books Tax Summary",
		filters={"parenttype": "Books Payment", "docstatus": 1, "reference_name": ("is", "not set")},
		pluck="parent",
		distinct=True,
	)
	for name in payments:
		link_realised_taxes(frappe.get_doc("Books Payment", name))


def link_realised_taxes(payment):
	"""Give each unlinked row its invoice; a row of several invoices splits by each one's tax share."""
	invoices = [
		(frappe.get_doc(REFERENCE_DOCTYPES[row.reference_type], row.reference_name), as_decimal(row.amount))
		for row in payment.payment_references
		if row.reference_type in REFERENCE_DOCTYPES
	]
	for row in [row for row in payment.taxes if not row.reference_name]:
		shares = _shares(invoices, row.from_account, as_decimal(row.amount))
		for idx, (invoice, amount) in enumerate(shares):
			values = {"reference_doctype": invoice.doctype, "reference_name": invoice.name, "amount": amount}
			if idx == 0:
				frappe.db.set_value(row.doctype, row.name, values)
			else:
				row_values = {**row.as_dict(no_default_fields=True), **values, "docstatus": payment.docstatus}
				payment.append("taxes", row_values).db_insert()


def _shares(invoices, from_account, amount):
	"""Each invoice's part of `amount`; the last takes what rounding leaves, so the parts add up."""
	weights = [
		(invoice, tax_share(invoice, tax, allocated))
		for invoice, allocated in invoices
		for tax in invoice.taxes
		if tax.account == from_account
	]
	if not weights:
		return []
	parts = [(invoice, weight) for invoice, weight in weights[:-1]]
	return [*parts, (weights[-1][0], amount - sum(weight for _invoice, weight in parts))]
