from collections import defaultdict
from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase

from frappe_books.returns import map_return
from frappe_books.tests.accounting import (
	foreign_currency,
	ledger_entries,
	make_account,
	make_customer,
	make_invoice,
	make_item,
	make_supplier,
	make_tax,
	set_company_value,
)

NO_FOLLOW_UPS = {"make_auto_payment": 0, "make_auto_stock_transfer": 0}


class IntegrationTestInvoicePosting(IntegrationTestCase):
	def setUp(self):
		self.ledgers = {
			"Books Sales Invoice": make_account("Receivable", account_type="Receivable").name,
			"Books Purchase Invoice": make_account(
				"Payable", root_type="Liability", account_type="Payable"
			).name,
		}
		self.income = make_account("Sales", root_type="Income", account_type="Income Account").name
		self.expense = make_account("Purchases", root_type="Expense", account_type="Expense Account").name
		self.tax_account = make_account("Tax", root_type="Liability", account_type="Tax").name
		self.discount = make_account("Discount", root_type="Expense", account_type="Expense Account").name
		set_company_value("default_discount_account", self.discount)
		self.item = make_item(self.income, self.expense, make_tax(self.tax_account).name).name

	def test_party_and_discount_post_opposite_the_items_and_taxes(self):
		# 2 x 100 less 10% is 180, with 10% tax 198. A sale posts its discount on its own.
		for is_return, party_side in ((False, "debit"), (True, "credit")):
			with self.subTest(is_return=is_return):
				invoice = self.submit_invoice("Books Sales Invoice", is_return)
				item_side = "credit" if party_side == "debit" else "debit"
				self.assertEqual(
					posted_amounts(invoice),
					{
						(self.ledgers["Books Sales Invoice"], party_side): Decimal("198"),
						(self.discount, party_side): Decimal("20"),
						(self.income, item_side): Decimal("200"),
						(self.tax_account, item_side): Decimal("18"),
					},
				)
				outstanding = Decimal(str(invoice.db_get("outstanding_amount")))
				self.assertEqual(outstanding, Decimal("-198" if is_return else "198"))

	def test_a_purchase_posts_its_rows_net_of_their_discount(self):
		# 2 x 100 less 10% is 180, with 10% tax 198, as ERPNext posts a purchase.
		doctype = "Books Purchase Invoice"
		for is_return, party_side in ((False, "credit"), (True, "debit")):
			with self.subTest(is_return=is_return):
				invoice = self.submit_invoice(doctype, is_return)
				item_side = "credit" if party_side == "debit" else "debit"
				self.assertEqual(
					posted_amounts(invoice),
					{
						(self.ledgers[doctype], party_side): Decimal("198"),
						(self.expense, item_side): Decimal("180"),
						(self.tax_account, item_side): Decimal("18"),
					},
				)
				outstanding = Decimal(str(invoice.db_get("outstanding_amount")))
				self.assertEqual(outstanding, Decimal("-198" if is_return else "198"))

	def test_a_row_posts_only_to_the_kind_of_account_its_item_takes(self):
		equity = make_account("Owner Capital", root_type="Equity").name
		for doctype in ("Books Sales Invoice", "Books Purchase Invoice"):
			for account in (equity, self.expense if doctype == "Books Sales Invoice" else self.income):
				with self.subTest(doctype=doctype, account=account):
					party = (make_customer if doctype == "Books Sales Invoice" else make_supplier)(
						self.ledgers[doctype]
					).name
					with self.assertRaisesRegex(frappe.ValidationError, "Row #1: .* must be of type"):
						make_invoice(
							doctype, party, self.ledgers[doctype], self.item, account, **NO_FOLLOW_UPS
						)

	def test_a_number_too_large_to_store_names_its_row(self):
		party = make_customer(self.ledgers["Books Sales Invoice"]).name
		row = {"item_code": self.item, "qty": 10**12, "price_list_rate": 10**6}
		with self.assertRaisesRegex(frappe.ValidationError, "Row #1: .* is too large"):
			make_invoice(
				"Books Sales Invoice",
				party,
				self.ledgers["Books Sales Invoice"],
				self.item,
				self.income,
				items=[row],
				**NO_FOLLOW_UPS,
			)

	def test_a_rate_too_large_to_round_names_its_row(self):
		party = make_customer(self.ledgers["Books Sales Invoice"]).name
		row = {"item_code": self.item, "qty": 1, "price_list_rate": 1e20}
		with self.assertRaisesRegex(frappe.ValidationError, "Row #1: .* is too large"):
			make_invoice(
				"Books Sales Invoice",
				party,
				self.ledgers["Books Sales Invoice"],
				self.item,
				self.income,
				items=[row],
				**NO_FOLLOW_UPS,
			)

	def test_a_ledger_amount_too_large_to_store_names_its_account(self):
		party = make_supplier(self.ledgers["Books Purchase Invoice"], default_currency=foreign_currency())
		rebate = make_account("Rebate", root_type="Liability", account_type="Tax").name
		item = make_item(self.income, self.expense).name
		# Each row's 4 * 10**11 is 8 * 10**11 in the company currency, and their account's expense is
		# 1.6 * 10**12; the rebate keeps the grand total at 9 * 10**11.
		row = {"item_code": item, "qty": 4, "price_list_rate": 10**11, "expense_account": self.expense}
		invoice = make_invoice(
			"Books Purchase Invoice",
			party.name,
			self.ledgers["Books Purchase Invoice"],
			self.item,
			self.expense,
			conversion_rate=2,
			items=[row, row],
			taxes=[{"charge_type": "Actual", "account_head": rebate, "tax_amount": -35 * 10**10}],
			**NO_FOLLOW_UPS,
		)
		with self.assertRaisesRegex(
			frappe.ValidationError, f"The ledger amount for {self.expense} is too large"
		):
			invoice.submit()

	def test_entries_that_round_to_zero_leave_their_cents_to_round_off(self):
		round_off = make_account("Round Off", root_type="Expense", account_type="Round Off").name
		set_company_value("round_off_account", round_off)
		doctype = "Books Purchase Invoice"
		item = make_item(self.income, self.expense).name
		freight = make_account("Freight In", root_type="Expense", account_type="Expense Account").name
		# Each row's 0.01 is 0.004 in the company currency, so posts nothing, but their 0.02 is 0.01.
		rows = [
			{
				"item_code": item,
				"qty": 1,
				"price_list_rate": 0.1,
				"discount_percentage": 90,
				"expense_account": account,
			}
			for account in (self.expense, freight)
		]
		party = make_supplier(self.ledgers[doctype], default_currency=foreign_currency()).name
		invoice = make_invoice(
			doctype,
			party,
			self.ledgers[doctype],
			item,
			self.expense,
			conversion_rate=0.4,
			items=rows,
			**NO_FOLLOW_UPS,
		).submit()
		self.assertEqual(
			posted_amounts(invoice),
			{(self.ledgers[doctype], "credit"): Decimal("0.01"), (round_off, "debit"): Decimal("0.01")},
		)

	def submit_invoice(self, doctype, is_return):
		is_purchase = doctype == "Books Purchase Invoice"
		party = (make_supplier if is_purchase else make_customer)(self.ledgers[doctype]).name
		item_account = self.expense if is_purchase else self.income
		invoice = make_invoice(
			doctype, party, self.ledgers[doctype], self.item, item_account, **NO_FOLLOW_UPS
		).submit()
		if not is_return:
			return invoice
		return map_return(doctype, invoice.name).update(NO_FOLLOW_UPS).insert().submit()


def posted_amounts(invoice):
	"""Sum the invoice's ledger entries by (account, side)."""
	amounts = defaultdict(Decimal)
	for row in ledger_entries(invoice.doctype, invoice.name):
		side = "debit" if row.debit else "credit"
		amounts[row.account, side] += Decimal(str(row.debit or row.credit))
	return dict(amounts)
