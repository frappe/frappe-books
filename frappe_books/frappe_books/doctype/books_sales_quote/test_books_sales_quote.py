# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from types import SimpleNamespace
from unittest.mock import patch

import frappe
from frappe.permissions import add_user_permission
from frappe.tests import IntegrationTestCase

from frappe_books.frappe_books.doctype.books_sales_quote.books_sales_quote import make_sales_invoice
from frappe_books.tests.accounting import (
	ensure_user,
	foreign_currency,
	make_account,
	make_item,
	make_party,
	unique_name,
)


class IntegrationTestBooksSalesQuote(IntegrationTestCase):
	def test_quote_calculates_without_posting_ledger(self):
		receivable = make_account("Receivable", account_type="Receivable")
		income = make_account("Income", root_type="Income", account_type="Income Account")
		expense = make_account("Expense", root_type="Expense", account_type="Expense Account")
		party = make_party(receivable.name)
		item = make_item(income.name, expense.name)
		quote = frappe.get_doc(
			{
				"doctype": "Books Sales Quote",
				"reference_type": "Books Party",
				"party": party.name,
				"date": frappe.utils.now_datetime(),
				"items": [{"item": item.name, "account": income.name, "rate": 25, "quantity": 2}],
			}
		).insert()
		quote.submit()

		self.assertEqual(quote.grand_total, 50)
		self.assertFalse(
			frappe.db.exists(
				"Books Ledger Entry",
				{"voucher_type": quote.doctype, "voucher_no": quote.name},
			)
		)

	def test_a_lead_follows_its_quotes(self):
		income = make_account("Income", root_type="Income", account_type="Income Account")
		expense = make_account("Expense", root_type="Expense", account_type="Expense Account")
		item = make_item(income.name, expense.name)
		receivable = make_account("Receivable", account_type="Receivable")
		for status, submitted, cancelled in (
			("Open", "Quotation", "Open"),
			("Do not Contact", "Do not Contact", "Do not Contact"),
			("Converted", "Converted", "Converted"),
		):
			with self.subTest(status=status):
				lead = frappe.get_doc(
					{"doctype": "Books Lead", "name": unique_name("Lead"), "status": status}
				).insert()
				if status == "Converted":
					make_party(receivable.name, from_lead=lead.name)
				quote = submit_lead_quote(lead.name, item)
				self.assertEqual(lead.db_get("status"), submitted)

				quote.cancel()
				self.assertEqual(lead.db_get("status"), cancelled)

	def test_a_leads_quote_bills_the_leads_customer(self):
		lead, quote = make_lead_quote()

		customer = make_sales_invoice(quote.name).party
		self.assertEqual(frappe.db.get_value("Books Party", {"from_lead": lead.name}), customer)
		self.assertEqual(make_sales_invoice(quote.name).party, customer)

	def test_a_leads_quote_makes_no_customer_on_a_get_request(self):
		lead, quote = make_lead_quote()

		with patch.object(frappe.local, "request", SimpleNamespace(method="GET"), create=True):
			self.assertRaises(frappe.PermissionError, make_sales_invoice, quote.name)
		self.assertFalse(frappe.db.exists("Books Party", {"from_lead": lead.name}))

	def test_a_leads_quote_refuses_a_customer_in_another_currency(self):
		lead, quote = make_lead_quote()
		receivable = make_account("Receivable", account_type="Receivable")
		make_party(receivable.name, from_lead=lead.name, currency=foreign_currency())

		self.assertRaisesRegex(
			frappe.ValidationError, f"bills in {foreign_currency()}", make_sales_invoice, quote.name
		)

	def test_a_leads_quote_keeps_its_rates_for_a_customer_in_its_currency(self):
		_lead, quote = make_lead_quote(rate=100)

		self.assertEqual(make_sales_invoice(quote.name).items[0].rate, 25)

	def test_a_leads_quote_bills_only_a_customer_the_user_can_read(self):
		lead, quote = make_lead_quote()
		receivable = make_account("Receivable", account_type="Receivable")
		make_party(receivable.name, from_lead=lead.name)
		user = ensure_user("books-quote-invoicer@example.com", "Books User")
		add_user_permission("Books Party", make_party(receivable.name).name, user)

		with self.set_user(user):
			self.assertRaises(frappe.PermissionError, make_sales_invoice, quote.name)

	def test_a_leads_quote_refuses_a_customer_of_its_name_not_linked_to_it(self):
		lead, quote = make_lead_quote()
		make_party(make_account("Receivable", account_type="Receivable").name, name=lead.name)

		self.assertRaisesRegex(
			frappe.ValidationError, "already exists and is not linked to lead", make_sales_invoice, quote.name
		)

	def test_deleting_a_quoted_leads_customer_puts_the_lead_at_quotation(self):
		income = make_account("Income", root_type="Income", account_type="Income Account")
		item = make_item(
			income.name, make_account("Expense", root_type="Expense", account_type="Expense Account").name
		)
		lead = frappe.get_doc({"doctype": "Books Lead", "name": unique_name("Lead")}).insert()
		customer = make_party(make_account("Receivable", account_type="Receivable").name, from_lead=lead.name)
		submit_lead_quote(lead.name, item)

		customer.delete()

		self.assertEqual(lead.db_get("status"), "Quotation")


def make_lead_quote(**item_values):
	"""Return a new lead and a submitted quote to it."""
	item = make_item(
		make_account("Income", root_type="Income", account_type="Income Account").name,
		make_account("Expense", root_type="Expense", account_type="Expense Account").name,
		**item_values,
	)
	lead = frappe.get_doc({"doctype": "Books Lead", "name": unique_name("Lead")}).insert()
	return lead, submit_lead_quote(lead.name, item)


def submit_lead_quote(lead, item):
	quote = frappe.get_doc(
		{
			"doctype": "Books Sales Quote",
			"reference_type": "Books Lead",
			"party": lead,
			"date": frappe.utils.now_datetime(),
			"items": [{"item": item.name, "account": item.income_account, "rate": 25, "quantity": 2}],
		}
	).insert()
	quote.submit()
	return quote
