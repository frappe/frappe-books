from decimal import Decimal
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import getdate
from requests.exceptions import ConnectionError

from frappe_books.accounting.money import company_currency
from frappe_books.currency import RATES_URL, get_exchange_rate
from frappe_books.tests.accounting import (
	foreign_currency,
	make_account,
	make_customer,
	make_invoice,
	make_item,
	make_supplier,
)

REQUEST = "frappe_books.currency.make_get_request"
DATE = "2026-09-01"


class IntegrationTestExchangeRate(IntegrationTestCase):
	def setUp(self):
		frappe.cache.delete_value(f"books_exchange_rate:{DATE}:EUR:USD")

	def test_fetched_rate_is_cached_and_only_codes_and_date_are_sent(self):
		with patch(REQUEST, return_value={"rates": {"USD": 1.1234}}) as request:
			self.assertEqual(get_exchange_rate("EUR", "USD", DATE), 1.1234)
			self.assertEqual(get_exchange_rate("EUR", "USD", DATE), 1.1234)

		request.assert_called_once_with(
			RATES_URL, params={"date": DATE, "base": "EUR", "symbols": "USD"}, timeout=5
		)

	def test_failed_fetch_gives_no_rate_and_waits_before_retrying(self):
		for reply in ({"side_effect": ConnectionError}, {"return_value": {"rates": {}}}):
			with self.subTest(reply=reply), patch(REQUEST, **reply) as request:
				frappe.cache.delete_value(f"books_exchange_rate:{DATE}:EUR:USD")
				self.assertIsNone(get_exchange_rate("EUR", "USD", DATE))
				self.assertIsNone(get_exchange_rate("EUR", "USD", DATE))
				request.assert_called_once()

	def test_invoice_fetches_a_missing_rate_for_its_date(self):
		receivable = make_account("FX Receivable", account_type="Receivable")
		income = make_account("FX Sales", root_type="Income", account_type="Income Account")
		item = make_item(income.name, make_account("FX Expense", root_type="Expense").name)
		party = make_customer(receivable.name, default_currency=foreign_currency())

		with patch("frappe_books.accounting.invoice.exchange_rate", return_value=80) as rate:
			invoice = make_invoice("Books Sales Invoice", party.name, receivable.name, item.name, income.name)

		self.assertEqual(invoice.conversion_rate, 80)
		rate.assert_called_with(invoice.currency, company_currency(), invoice.posting_date)

	def test_invoice_stores_its_rate_rounded_to_nine_decimals(self):
		receivable = make_account("FX Receivable", account_type="Receivable")
		income = make_account("FX Sales", root_type="Income", account_type="Income Account")
		item = make_item(income.name, make_account("FX Expense", root_type="Expense").name)
		party = make_customer(receivable.name, default_currency=foreign_currency())

		with patch("frappe_books.accounting.invoice.exchange_rate", return_value=0.01198567894):
			invoice = make_invoice("Books Sales Invoice", party.name, receivable.name, item.name, income.name)

		self.assertEqual(invoice.conversion_rate, Decimal("0.011985679"))
		self.assertEqual(invoice.meta.get_field("conversion_rate").precision, "9")

	def test_invoice_dated_by_a_date_object_fetches_its_rate(self):
		# Data Import sets dates as date objects.
		receivable = make_account("FX Receivable", account_type="Receivable")
		income = make_account("FX Sales", root_type="Income", account_type="Income Account")
		item = make_item(income.name, make_account("FX Expense", root_type="Expense").name)
		currency = foreign_currency()
		party = make_customer(receivable.name, default_currency=currency)
		date = getdate()
		frappe.cache.delete_value(f"books_exchange_rate:{date}:{currency}:{company_currency()}")

		with patch(REQUEST, return_value={"rates": {company_currency(): 80}}):
			invoice = make_invoice(
				"Books Sales Invoice", party.name, receivable.name, item.name, income.name, posting_date=date
			)

		self.assertEqual(invoice.conversion_rate, 80)

	def test_a_new_party_currency_takes_its_rate_and_prices_again(self):
		income = make_account("FX Sales", root_type="Income", account_type="Income Account")
		expense = make_account("FX Expense", root_type="Expense", account_type="Expense Account")
		item = make_item(income.name, expense.name, standard_rate=100)
		for doctype, make_party, account_type, root_type, item_account in (
			("Books Sales Invoice", make_customer, "Receivable", "Asset", income),
			("Books Purchase Invoice", make_supplier, "Payable", "Liability", expense),
		):
			with self.subTest(doctype=doctype):
				account = make_account("FX Party", root_type=root_type, account_type=account_type).name
				invoice = make_invoice(
					doctype, make_party(account).name, account, item.name, item_account.name
				)
				invoice = frappe.get_doc(doctype, invoice.name)
				invoice.set(
					invoice.party_field, make_party(account, default_currency=foreign_currency()).name
				)
				with patch("frappe_books.accounting.invoice.exchange_rate", return_value=80):
					invoice.save()

				self.assertEqual((invoice.conversion_rate, invoice.items[0].price_list_rate), (80, 1.25))
