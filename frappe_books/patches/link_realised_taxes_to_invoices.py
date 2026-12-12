import frappe

from frappe_books.accounting.money import as_decimal
from frappe_books.accounting.payment import REFERENCE_DOCTYPES, tax_share


def execute():
	"""Link realised tax rows saved before they kept their invoice, so later payments count them."""
	payments = frappe.get_all(
		"Books Realised Tax",
		filters={"parenttype": "Books Payment Entry", "docstatus": 1, "reference_name": ("is", "not set")},
		pluck="parent",
		distinct=True,
	)
	for name in payments:
		link_realised_taxes(frappe.get_doc("Books Payment Entry", name))


def link_realised_taxes(payment):
	"""Give each unlinked row its invoice; a row of several invoices splits by each one's tax share."""
	invoices = [
		(frappe.get_doc(row.reference_doctype, row.reference_name), as_decimal(row.allocated_amount))
		for row in payment.references
		if row.reference_doctype in REFERENCE_DOCTYPES
	]
	for row in [row for row in payment.realised_taxes if not row.reference_name]:
		shares = _shares(invoices, row.from_account, as_decimal(row.amount))
		for idx, (invoice, amount) in enumerate(shares):
			values = {"reference_doctype": invoice.doctype, "reference_name": invoice.name, "amount": amount}
			if idx == 0:
				frappe.db.set_value(row.doctype, row.name, values)
			else:
				row_values = {**row.as_dict(no_default_fields=True), **values, "docstatus": payment.docstatus}
				payment.append("realised_taxes", row_values).db_insert()


def _shares(invoices, from_account, amount):
	"""Each invoice's part of `amount`; the last takes what rounding leaves, so the parts add up.

	The parts are unsigned, as these payments booked them.
	"""
	weights = [
		(invoice, abs(tax_share(invoice, tax, allocated)))
		for invoice, allocated in invoices
		for tax in invoice.taxes
		if tax.account_head == from_account
	]
	if not weights:
		return []
	parts = [(invoice, weight) for invoice, weight in weights[:-1]]
	return [*parts, (weights[-1][0], amount - sum(weight for _invoice, weight in parts))]
