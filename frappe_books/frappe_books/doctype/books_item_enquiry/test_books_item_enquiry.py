# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from frappe_books.tests.accounting import make_account, make_customer


class IntegrationTestBooksItemEnquiry(IntegrationTestCase):
	def test_an_enquiry_without_a_contact_takes_its_customers_mobile_number(self):
		receivable = make_account("Enquiry Receivable", account_type="Receivable")
		customer = make_customer(receivable.name, mobile_no="+919876543210").name
		preview = frappe.new_doc("Books Item Enquiry", item="Tea", customer=customer)
		preview.preview()
		saved = frappe.get_doc(
			{"doctype": "Books Item Enquiry", "item": "Tea", "customer": customer}
		).insert()
		typed = frappe.new_doc("Books Item Enquiry", item="Tea", customer=customer, contact="Front desk")
		typed.preview()

		self.assertEqual(
			(preview.contact, saved.contact, typed.contact), ("+919876543210", "+919876543210", "Front desk")
		)
