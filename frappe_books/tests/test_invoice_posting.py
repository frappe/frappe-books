from collections import defaultdict
from decimal import Decimal

import frappe
from frappe.model.base_document import get_controller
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
	post_as_before_net_rows,
	set_company_value,
)

NO_FOLLOW_UPS = {"make_auto_payment": 0, "make_auto_stock_transfer": 0}
# Sales debit the party and purchases credit it; a return reverses its invoice.
PARTY_SIDES = (
	("Books Sales Invoice", False, "debit"),
	("Books Purchase Invoice", False, "credit"),
	("Books Sales Invoice", True, "credit"),
	("Books Purchase Invoice", True, "debit"),
)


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
		self.item_accounts = {"Books Sales Invoice": self.income, "Books Purchase Invoice": self.expense}

	def test_rows_post_net_of_their_discount_opposite_the_party(self):
		# 2 x 100 less 10% is 180, with 10% tax 198, as ERPNext posts an invoice.
		for doctype, is_return, party_side in PARTY_SIDES:
			with self.subTest(doctype=doctype, is_return=is_return):
				invoice = self.submit_invoice(doctype, is_return)
				item_side = "credit" if party_side == "debit" else "debit"
				self.assertEqual(
					posted_amounts(invoice),
					{
						(self.ledgers[doctype], party_side): Decimal("198"),
						(self.item_accounts[doctype], item_side): Decimal("180"),
						(self.tax_account, item_side): Decimal("18"),
					},
				)
				outstanding = Decimal(str(invoice.db_get("outstanding_amount")))
				self.assertEqual(outstanding, Decimal("-198" if is_return else "198"))

	def test_a_return_posts_its_discount_on_its_own_when_its_original_did(self):
		# The original posted its row's 200 and its discount of 20 on its own, so its return reverses them.
		for doctype, _is_return, party_side in PARTY_SIDES[2:]:
			with self.subTest(doctype=doctype):
				original = self.submit_invoice(doctype, is_return=False)
				post_as_before_net_rows(original)
				invoice = map_return(doctype, original.name).update(NO_FOLLOW_UPS).insert().submit()
				item_side = "credit" if party_side == "debit" else "debit"
				self.assertEqual(
					posted_amounts(invoice),
					{
						(self.ledgers[doctype], party_side): Decimal("198"),
						(self.discount, party_side): Decimal("20"),
						(self.item_accounts[doctype], item_side): Decimal("200"),
						(self.tax_account, item_side): Decimal("18"),
					},
				)

	def test_returns_of_an_invoice_with_a_charge_on_the_discount_account_post_net(self):
		# 2 x 100 less 10% is 180, with a rebate of 10 on the discount account 170.
		item = make_item(self.income, self.expense).name
		original = make_invoice(
			"Books Sales Invoice",
			make_customer(self.ledgers["Books Sales Invoice"]).name,
			self.ledgers["Books Sales Invoice"],
			item,
			self.income,
			taxes=[{"charge_type": "Actual", "account_head": self.discount, "tax_amount": -10}],
			**NO_FOLLOW_UPS,
		).submit()
		receivable = self.ledgers[original.doctype]

		# The first return takes back 1 and the whole rebate; the second the other 1, without its emptied rebate.
		first = map_return(original.doctype, original.name).update(NO_FOLLOW_UPS)
		first.items[0].qty = -1
		first.insert().submit()
		second = map_return(original.doctype, original.name).update({**NO_FOLLOW_UPS, "taxes": []})
		second.insert().submit()

		self.assertEqual(
			(posted_amounts(first), posted_amounts(second)),
			(
				{
					(receivable, "credit"): Decimal("80"),
					(self.discount, "credit"): Decimal("10"),
					(self.income, "debit"): Decimal("90"),
				},
				{(receivable, "credit"): Decimal("90"), (self.income, "debit"): Decimal("90")},
			),
		)

	def test_a_discount_after_tax_posts_to_the_discount_account(self):
		# 2 x 100 with 10% tax is 220, less 10% is 198.
		for doctype, is_return, party_side in PARTY_SIDES:
			with self.subTest(doctype=doctype, is_return=is_return):
				invoice = self.submit_invoice(doctype, is_return, discount_after_tax=1)
				item_side = "credit" if party_side == "debit" else "debit"
				self.assertEqual(
					posted_amounts(invoice),
					{
						(self.ledgers[doctype], party_side): Decimal("198"),
						(self.discount, party_side): Decimal("22"),
						(self.item_accounts[doctype], item_side): Decimal("200"),
						(self.tax_account, item_side): Decimal("20"),
					},
				)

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
		item = make_item(self.income, self.expense).name
		other_accounts = {
			"Books Sales Invoice": make_account(
				"Services", root_type="Income", account_type="Income Account"
			).name,
			"Books Purchase Invoice": make_account(
				"Freight In", root_type="Expense", account_type="Expense Account"
			).name,
		}
		# Each row's 0.01 is 0.004 in the company currency, so posts nothing, but their 0.02 is 0.01.
		for doctype, party_side in (("Books Sales Invoice", "debit"), ("Books Purchase Invoice", "credit")):
			with self.subTest(doctype=doctype):
				account_field = get_controller(doctype).item_account_field
				rows = [
					{
						"item_code": item,
						"qty": 1,
						"price_list_rate": 0.1,
						"discount_percentage": 90,
						account_field: account,
					}
					for account in (self.item_accounts[doctype], other_accounts[doctype])
				]
				make_party = make_supplier if doctype == "Books Purchase Invoice" else make_customer
				party = make_party(self.ledgers[doctype], default_currency=foreign_currency()).name
				invoice = make_invoice(
					doctype,
					party,
					self.ledgers[doctype],
					item,
					self.item_accounts[doctype],
					conversion_rate=0.4,
					items=rows,
					**NO_FOLLOW_UPS,
				).submit()
				round_off_side = "debit" if party_side == "credit" else "credit"
				self.assertEqual(
					posted_amounts(invoice),
					{
						(self.ledgers[doctype], party_side): Decimal("0.01"),
						(round_off, round_off_side): Decimal("0.01"),
					},
				)

	def submit_invoice(self, doctype, is_return, **values):
		is_purchase = doctype == "Books Purchase Invoice"
		party = (make_supplier if is_purchase else make_customer)(self.ledgers[doctype]).name
		invoice = make_invoice(
			doctype,
			party,
			self.ledgers[doctype],
			self.item,
			self.item_accounts[doctype],
			**NO_FOLLOW_UPS,
			**values,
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
