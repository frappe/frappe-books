from collections import defaultdict
from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase

from frappe_books.accounting.returns import map_return
from frappe_books.tests.accounting import (
	foreign_currency,
	ledger_entries,
	make_account,
	make_invoice,
	make_item,
	make_party,
	make_tax,
	post_purchase_as_before_net_rows,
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
		frappe.db.set_single_value("Books Accounting Settings", "discount_account", self.discount)
		self.item = make_item(self.income, self.expense, make_tax(self.tax_account).name).name

	def test_rows_post_net_of_their_discount_and_a_discount_after_tax_posts_on_its_own(self):
		# 2 x 100 less 10% is 180, with 10% tax 198, as ERPNext posts it. After tax, 220 less 10% is 198.
		for doctype, is_return, party_side in (
			("Books Sales Invoice", False, "debit"),
			("Books Purchase Invoice", False, "credit"),
			("Books Sales Invoice", True, "credit"),
			("Books Purchase Invoice", True, "debit"),
		):
			for discount_after_tax in (0, 1):
				with self.subTest(
					doctype=doctype, is_return=is_return, discount_after_tax=discount_after_tax
				):
					invoice = self.submit_invoice(doctype, is_return, discount_after_tax=discount_after_tax)
					item_account = self.expense if doctype == "Books Purchase Invoice" else self.income
					item_side = "credit" if party_side == "debit" else "debit"
					expected = {
						(self.ledgers[doctype], party_side): Decimal("198"),
						(item_account, item_side): Decimal("180"),
						(self.tax_account, item_side): Decimal("18"),
					}
					if discount_after_tax:
						expected |= {
							(self.discount, party_side): Decimal("22"),
							(item_account, item_side): Decimal("200"),
							(self.tax_account, item_side): Decimal("20"),
						}
					self.assertEqual(posted_amounts(invoice), expected)
					outstanding = Decimal(str(invoice.db_get("outstanding_amount")))
					self.assertEqual(outstanding, Decimal("-198" if is_return else "198"))

	def test_a_return_posts_its_discount_on_its_own_when_its_original_did(self):
		purchase = self.submit_invoice("Books Purchase Invoice", is_return=False)
		post_purchase_as_before_net_rows(purchase)

		debit_note = map_return(purchase.doctype, purchase.name).update(NO_FOLLOW_UPS).insert().submit()

		self.assertEqual(
			posted_amounts(debit_note),
			{
				(self.ledgers[purchase.doctype], "debit"): Decimal("198"),
				(self.discount, "debit"): Decimal("20"),
				(self.expense, "credit"): Decimal("200"),
				(self.tax_account, "credit"): Decimal("18"),
			},
		)

	def test_a_negative_tax_posts_on_the_party_side(self):
		withholding = make_account("Withholding", root_type="Asset", account_type="Tax").name
		tax = make_tax(self.tax_account)
		tax.append("details", {"account": withholding, "rate": -2})
		self.item = make_item(self.income, self.expense, tax.save().name).name
		# 180 net, 10% tax is 18 and -2% withholding is -3.6.
		for doctype, is_return, party_side in (
			("Books Sales Invoice", False, "debit"),
			("Books Purchase Invoice", False, "credit"),
			("Books Sales Invoice", True, "credit"),
			("Books Purchase Invoice", True, "debit"),
		):
			with self.subTest(doctype=doctype, is_return=is_return):
				invoice = self.submit_invoice(doctype, is_return)
				item_account = self.expense if doctype == "Books Purchase Invoice" else self.income
				item_side = "credit" if party_side == "debit" else "debit"
				self.assertEqual(
					posted_amounts(invoice),
					{
						(self.ledgers[doctype], party_side): Decimal("194.4"),
						(withholding, party_side): Decimal("3.6"),
						(item_account, item_side): Decimal("180"),
						(self.tax_account, item_side): Decimal("18"),
					},
				)

	def test_a_negative_tax_cannot_make_the_grand_total_negative(self):
		tax = make_tax(self.tax_account, rate=-150).name
		item = make_item(self.income, self.expense, tax).name
		party = make_party(self.ledgers["Books Sales Invoice"]).name
		with self.assertRaisesRegex(frappe.ValidationError, "cannot make the grand total negative"):
			make_invoice(
				"Books Sales Invoice",
				party,
				self.ledgers["Books Sales Invoice"],
				item,
				self.income,
				**NO_FOLLOW_UPS,
			)

	def test_a_row_posts_only_to_the_kind_of_account_its_item_takes(self):
		equity = make_account("Owner Capital", root_type="Equity").name
		for doctype in ("Books Sales Invoice", "Books Purchase Invoice"):
			for account in (equity, self.expense if doctype == "Books Sales Invoice" else self.income):
				with self.subTest(doctype=doctype, account=account):
					role = "Supplier" if doctype == "Books Purchase Invoice" else "Customer"
					party = make_party(self.ledgers[doctype], role=role).name
					with self.assertRaisesRegex(frappe.ValidationError, "Row #1: .* must be of type"):
						make_invoice(
							doctype, party, self.ledgers[doctype], self.item, account, **NO_FOLLOW_UPS
						)

	def test_a_tax_row_has_no_rate_when_its_items_rates_differ(self):
		other = make_item(self.income, self.expense, make_tax(self.tax_account, rate=5).name).name
		party = make_party(self.ledgers["Books Sales Invoice"]).name
		rows = [{"item": item, "rate": 100, "quantity": 1} for item in (self.item, other)]
		# Both items tax one account, at 10% and 5%.
		for items, rate, amount in ((rows[:1], 10, 10), (rows, 0, 15)):
			with self.subTest(rate=rate):
				invoice = make_invoice(
					"Books Sales Invoice",
					party,
					self.ledgers["Books Sales Invoice"],
					self.item,
					self.income,
					items=items,
					**NO_FOLLOW_UPS,
				)
				self.assertEqual([(row.rate, row.amount) for row in invoice.taxes], [(rate, amount)])

	def test_a_number_too_large_to_store_names_its_row(self):
		party = make_party(self.ledgers["Books Sales Invoice"]).name
		row = {"item": self.item, "quantity": 10**12, "rate": 10**6}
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
		party = make_party(self.ledgers["Books Sales Invoice"]).name
		row = {"item": self.item, "quantity": 1, "rate": 1e20}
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
		payable = self.ledgers["Books Purchase Invoice"]
		party = make_party(payable, role="Supplier", currency=foreign_currency()).name
		# 6 * 10**11 is 1.2 * 10**12 in the company currency; the discount after tax halves the grand total.
		row = {"item": self.item, "quantity": 1, "rate": 6 * 10**11, "item_discount_percent": 50, "tax": ""}
		invoice = make_invoice(
			"Books Purchase Invoice",
			party,
			payable,
			self.item,
			self.expense,
			exchange_rate=2,
			discount_after_tax=1,
			items=[{**row, "account": self.expense}],
			**NO_FOLLOW_UPS,
		)
		with self.assertRaisesRegex(
			frappe.ValidationError, f"The ledger amount for {self.expense} is too large"
		):
			invoice.submit()

	def submit_invoice(self, doctype, is_return, **values):
		role = "Supplier" if doctype == "Books Purchase Invoice" else "Customer"
		party = make_party(self.ledgers[doctype], role=role).name
		item_account = self.expense if role == "Supplier" else self.income
		invoice = make_invoice(
			doctype, party, self.ledgers[doctype], self.item, item_account, **NO_FOLLOW_UPS, **values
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
