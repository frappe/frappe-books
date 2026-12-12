import frappe

from frappe_books.doctypes import INVOICE_DOCTYPES
from frappe_books.status import store_status


def execute():
	"""Store the status of invoices with a return again: they show what they owe until they are settled."""
	for doctype in INVOICE_DOCTYPES:
		originals = frappe.get_all(
			doctype,
			filters={"docstatus": 1, "return_against": ("is", "set")},
			pluck="return_against",
			distinct=True,
		)
		for name in originals:
			store_status(frappe.get_doc(doctype, name))
