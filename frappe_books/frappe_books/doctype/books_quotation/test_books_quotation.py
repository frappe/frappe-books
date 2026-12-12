# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.permissions import add_user_permission
from frappe.tests import IntegrationTestCase

from frappe_books.frappe_books.doctype.books_quotation.books_quotation import make_sales_invoice
from frappe_books.tests.accounting import (
	ensure_user,
	foreign_currency,
	make_account,
	make_customer,
	make_item,
	make_supplier,
	unique_name,
)


class IntegrationTestBooksQuotation(IntegrationTestCase):
	def test_quote_calculates_without_posting_ledger(self):
		receivable = make_account("Receivable", account_type="Receivable")
		income = make_account("Income", root_type="Income", account_type="Income Account")
		expense = make_account("Expense", root_type="Expense", account_type="Expense Account")
		party = make_customer(receivable.name)
		item = make_item(income.name, expense.name)
		quote = frappe.get_doc(
			{
				"doctype": "Books Quotation",
				"quotation_to": "Books Customer",
				"party_name": party.name,
				"transaction_date": frappe.utils.nowdate(),
				"items": [{"item_code": item.name, "price_list_rate": 25, "qty": 2}],
			}
		).insert()
		quote.submit()

		self.assertEqual((quote.grand_total, quote.status), (50, "Open"))
		self.assertFalse(
			frappe.db.exists(
				"Books GL Entry",
				{"voucher_type": quote.doctype, "voucher_no": quote.name},
			)
		)

	def test_a_lead_follows_its_quotes(self):
		income = make_account("Income", root_type="Income", account_type="Income Account")
		expense = make_account("Expense", root_type="Expense", account_type="Expense Account")
		item = make_item(income.name, expense.name)
		receivable = make_account("Receivable", account_type="Receivable")
		for status, submitted, cancelled in (
			("Lead", "Quotation", "Open"),
			("Do Not Contact", "Do Not Contact", "Do Not Contact"),
			("Converted", "Converted", "Converted"),
		):
			with self.subTest(status=status):
				lead = frappe.get_doc(
					{"doctype": "Books Lead", "lead_name": unique_name("Lead"), "status": status}
				).insert()
				if status == "Converted":
					make_customer(receivable.name, lead_name=lead.name)
				quote = submit_lead_quote(lead.name, item.name)
				self.assertEqual(lead.db_get("status"), submitted)

				quote.cancel()
				self.assertEqual(lead.db_get("status"), cancelled)

	def test_a_leads_quote_bills_the_leads_customer(self):
		item = make_item(
			make_account("Income", root_type="Income", account_type="Income Account").name,
			make_account("Expense", root_type="Expense", account_type="Expense Account").name,
		)
		lead = frappe.get_doc({"doctype": "Books Lead", "lead_name": unique_name("Lead")}).insert()
		quote = submit_lead_quote(lead.name, item.name)

		customer = make_sales_invoice(quote.name).customer
		self.assertEqual(frappe.db.get_value("Books Customer", {"lead_name": lead.name}), customer)
		self.assertEqual(make_sales_invoice(quote.name).customer, customer)

	def test_a_leads_quote_refuses_a_customer_in_another_currency(self):
		item = make_item(
			make_account("Income", root_type="Income", account_type="Income Account").name,
			make_account("Expense", root_type="Expense", account_type="Expense Account").name,
		)
		lead = frappe.get_doc({"doctype": "Books Lead", "lead_name": unique_name("Lead")}).insert()
		receivable = make_account("Receivable", account_type="Receivable")
		make_customer(receivable.name, lead_name=lead.name, default_currency=foreign_currency())
		quote = submit_lead_quote(lead.name, item.name)

		self.assertRaisesRegex(
			frappe.ValidationError, f"bills in {foreign_currency()}", make_sales_invoice, quote.name
		)

	def test_a_leads_quote_keeps_its_rates_for_a_customer_in_its_currency(self):
		item = make_item(
			make_account("Income", root_type="Income", account_type="Income Account").name,
			make_account("Expense", root_type="Expense", account_type="Expense Account").name,
			standard_rate=100,
		)
		lead = frappe.get_doc({"doctype": "Books Lead", "lead_name": unique_name("Lead")}).insert()
		quote = submit_lead_quote(lead.name, item.name)

		self.assertEqual(make_sales_invoice(quote.name).items[0].price_list_rate, 25)

	def test_a_leads_quote_bills_a_customer_with_no_currency_in_the_company_currency(self):
		item = make_item(
			make_account("Income", root_type="Income", account_type="Income Account").name,
			make_account("Expense", root_type="Expense", account_type="Expense Account").name,
		)
		lead = frappe.get_doc({"doctype": "Books Lead", "lead_name": unique_name("Lead")}).insert()
		receivable = make_account("Receivable", account_type="Receivable")
		customer = make_customer(receivable.name, lead_name=lead.name)
		frappe.db.set_value("Books Customer", customer.name, "default_currency", None)
		quote = submit_lead_quote(lead.name, item.name)

		self.assertEqual(make_sales_invoice(quote.name).customer, customer.name)

	def test_a_leads_quote_bills_only_a_customer_the_user_can_read(self):
		item = make_item(
			make_account("Income", root_type="Income", account_type="Income Account").name,
			make_account("Expense", root_type="Expense", account_type="Expense Account").name,
		)
		lead = frappe.get_doc({"doctype": "Books Lead", "lead_name": unique_name("Lead")}).insert()
		receivable = make_account("Receivable", account_type="Receivable")
		make_customer(receivable.name, lead_name=lead.name)
		quote = submit_lead_quote(lead.name, item.name)
		user = ensure_user("books-quote-invoicer@example.com", "Books User")
		add_user_permission("Books Customer", make_customer(receivable.name).name, user)

		with self.set_user(user):
			self.assertRaises(frappe.PermissionError, make_sales_invoice, quote.name)

	def test_a_leads_quote_refuses_a_customer_of_its_name_not_linked_to_it(self):
		item = make_item(
			make_account("Income", root_type="Income", account_type="Income Account").name,
			make_account("Expense", root_type="Expense", account_type="Expense Account").name,
		)
		lead = frappe.get_doc({"doctype": "Books Lead", "lead_name": unique_name("Lead")}).insert()
		make_customer(
			make_account("Receivable", account_type="Receivable").name, customer_name=lead.lead_name
		)
		quote = submit_lead_quote(lead.name, item.name)

		self.assertRaisesRegex(
			frappe.ValidationError, "already exists and is not linked to lead", make_sales_invoice, quote.name
		)

	def test_a_quotation_goes_only_to_a_customer_or_a_lead(self):
		supplier = make_supplier(make_account("Payable", root_type="Liability", account_type="Payable").name)
		# A doctype without party defaults gets the same message.
		for party_type, party in (("Books Supplier", supplier.name), ("User", "Administrator")):
			with self.subTest(party_type=party_type):
				quotation = frappe.get_doc(
					{"doctype": "Books Quotation", "quotation_to": party_type, "party_name": party}
				)
				self.assertRaisesRegex(
					frappe.ValidationError, "goes to a customer or a lead", quotation.insert
				)

	def test_deleting_a_quoted_leads_customer_puts_the_lead_at_quotation(self):
		item = make_item(
			make_account("Income", root_type="Income", account_type="Income Account").name,
			make_account("Expense", root_type="Expense", account_type="Expense Account").name,
		)
		lead = frappe.get_doc({"doctype": "Books Lead", "lead_name": unique_name("Lead")}).insert()
		customer = make_customer(
			make_account("Receivable", account_type="Receivable").name, lead_name=lead.name
		)
		submit_lead_quote(lead.name, item.name)

		customer.delete()

		self.assertEqual(lead.db_get("status"), "Quotation")


def submit_lead_quote(lead, item):
	quote = frappe.get_doc(
		{
			"doctype": "Books Quotation",
			"quotation_to": "Books Lead",
			"party_name": lead,
			"transaction_date": frappe.utils.nowdate(),
			"items": [{"item_code": item, "price_list_rate": 25, "qty": 2}],
		}
	).insert()
	quote.submit()
	return quote
