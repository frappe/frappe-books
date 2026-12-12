# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from decimal import Decimal

import frappe
from frappe.api.v2 import run_doc_method
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, nowdate, set_request

from frappe_books.accounting.money import as_decimal
from frappe_books.company import company_value
from frappe_books.frappe_books.doctype.books_stock_entry.test_books_stock_entry import make_movement
from frappe_books.tests.accounting import (
	ensure_user,
	ledger_entries,
	make_account,
	make_customer,
	make_item,
	make_number_series,
	make_supplier,
)

READ_ONLY_USER = "books-journal-preview-reader@example.com"

# On IntegrationTestCase, the doctype test records and all
# link-field test record dependencies are recursively loaded
# Use these module variables to add/remove to/from that list
EXTRA_TEST_RECORD_DEPENDENCIES = []  # eg. ["User"]
IGNORE_TEST_RECORD_DEPENDENCIES = []  # eg. ["User"]


class IntegrationTestBooksJournalEntry(IntegrationTestCase):
	def setUp(self):
		self.cash = make_account("Test Cash")
		self.equity = make_account("Test Equity", root_type="Equity")

	def test_submit_posts_balanced_ledger_entries(self):
		journal_entry = make_journal_entry(
			[
				{"account": self.cash.name, "debit_in_account_currency": 125.50},
				{"account": self.equity.name, "credit_in_account_currency": 125.50},
			]
		)
		journal_entry.submit()

		entries = ledger_entries(journal_entry.doctype, journal_entry.name)
		self.assertEqual(len(entries), 2)
		self.assertEqual(sum(as_decimal(entry.debit) for entry in entries), Decimal("125.5"))
		self.assertEqual(sum(as_decimal(entry.credit) for entry in entries), Decimal("125.5"))

	def test_cancel_posts_reversals(self):
		journal_entry = make_journal_entry(
			[
				{"account": self.cash.name, "debit_in_account_currency": 50},
				{"account": self.equity.name, "credit_in_account_currency": 50},
			]
		)
		journal_entry.submit()
		journal_entry.cancel()

		entries = ledger_entries(journal_entry.doctype, journal_entry.name)
		self.assertEqual(len(entries), 4)
		self.assertEqual(sum(flt(entry.debit, 2) for entry in entries), 100)
		self.assertEqual(sum(flt(entry.credit, 2) for entry in entries), 100)
		originals, reversals = entries[:2], entries[2:]
		self.assertCountEqual(
			[(entry.account, entry.credit, entry.debit) for entry in originals],
			[(entry.account, entry.debit, entry.credit) for entry in reversals],
		)
		self.assertTrue(all(entry.is_cancelled for entry in entries))

	def test_save_copies_account_amounts_to_company_amounts(self):
		# Books has one currency, so the company amounts are the account amounts; stale ones are replaced.
		journal_entry = make_journal_entry(
			[
				{"account": self.cash.name, "debit_in_account_currency": 40, "credit": 7},
				{"account": self.equity.name, "credit_in_account_currency": 40, "debit": 3},
			]
		)
		journal_entry.reload()

		self.assertEqual(
			[(flt(row.debit), flt(row.credit)) for row in journal_entry.accounts], [(40, 0), (0, 40)]
		)
		self.assertEqual((flt(journal_entry.total_debit), flt(journal_entry.total_credit)), (40, 40))

	def test_rejects_unbalanced_entry(self):
		journal_entry = frappe.get_doc(
			{
				"doctype": "Books Journal Entry",
				"posting_date": nowdate(),
				"accounts": [
					{"account": self.cash.name, "debit_in_account_currency": 10},
					{"account": self.equity.name, "credit_in_account_currency": 9},
				],
			}
		)
		self.assertRaises(frappe.ValidationError, journal_entry.insert)

	def test_fractional_amounts_balance(self):
		journal_entry = make_journal_entry(
			[
				{"account": self.cash.name, "debit_in_account_currency": 0.1},
				{"account": self.cash.name, "debit_in_account_currency": 0.2},
				{"account": self.equity.name, "credit_in_account_currency": 0.3},
			]
		)
		journal_entry.submit()

		entries = ledger_entries(journal_entry.doctype, journal_entry.name)
		self.assertEqual(flt(sum(entry.debit for entry in entries), 2), 0.3)
		self.assertEqual(flt(sum(entry.credit for entry in entries), 2), 0.3)

	def test_posts_amounts_rounded_to_currency(self):
		journal_entry = make_journal_entry(
			[
				{"account": self.cash.name, "debit_in_account_currency": 10.005},
				{"account": self.equity.name, "credit_in_account_currency": 10.005},
			]
		)
		journal_entry.submit()

		entries = ledger_entries(journal_entry.doctype, journal_entry.name)
		self.assertEqual(sum(as_decimal(entry.debit) for entry in entries), Decimal("10.01"))
		self.assertEqual(sum(as_decimal(entry.credit) for entry in entries), Decimal("10.01"))

	def test_save_rounds_amounts_to_currency_before_balancing(self):
		journal_entry = make_journal_entry(
			[
				{"account": self.cash.name, "debit_in_account_currency": 2.345},
				{"account": self.cash.name, "debit_in_account_currency": 2.345},
				{"account": self.equity.name, "credit_in_account_currency": 4.695},
			]
		)
		self.assertEqual(
			[(row.debit_in_account_currency, row.debit) for row in journal_entry.accounts[:2]],
			[(Decimal("2.35"), Decimal("2.35"))] * 2,
		)
		self.assertEqual(journal_entry.total_credit, Decimal("4.70"))

		journal_entry.accounts[2].credit_in_account_currency = 4.69
		with self.assertRaisesRegex(frappe.ValidationError, "must equal total credit"):
			journal_entry.save()

	def test_an_amount_below_the_currency_unit_is_no_amount(self):
		with self.assertRaisesRegex(frappe.ValidationError, "either a debit or a credit"):
			make_journal_entry(
				[
					{"account": self.cash.name, "debit_in_account_currency": 0.004},
					{"account": self.equity.name, "credit_in_account_currency": 0.004},
				]
			)

	def test_a_row_posts_its_party(self):
		receivable = make_account("Test Debtors", account_type="Receivable")
		customer = make_customer(receivable.name)
		journal_entry = make_journal_entry(
			[
				{
					"account": receivable.name,
					"party_type": "Books Customer",
					"party": customer.name,
					"debit_in_account_currency": 40,
				},
				{"account": self.equity.name, "credit_in_account_currency": 40},
			]
		)
		journal_entry.submit()

		entries = frappe.get_all(
			"Books GL Entry",
			filters={"voucher_no": journal_entry.name},
			fields=["account", "party_type", "party"],
			as_list=True,
		)
		self.assertCountEqual(
			[tuple(entry) for entry in entries],
			[(receivable.name, "Books Customer", customer.name), (self.equity.name, None, None)],
		)

	def test_a_row_party_suits_its_account(self):
		receivable = make_account("Test Debtors", account_type="Receivable")
		payable = make_account("Test Creditors", root_type="Liability", account_type="Payable")
		supplier = make_supplier(payable.name)
		for party_type, party, message in (
			("Books Supplier", supplier.name, "Party Type Supplier have different account types"),
			("Books Supplier", None, "Party is mandatory"),
		):
			with self.subTest(party_type=party_type, party=party):
				row = {"account": receivable.name, "party_type": party_type, "party": party}
				with self.assertRaisesRegex(frappe.ValidationError, message):
					make_journal_entry(
						[
							{**row, "debit_in_account_currency": 40},
							{"account": self.equity.name, "credit_in_account_currency": 40},
						]
					)

	def test_a_journal_entry_posts_to_a_stock_account_only_to_correct_it(self):
		frappe.db.set_single_value("Books Accounting Settings", "enable_inventory", 1)
		income = make_account("Test Income", root_type="Income")
		received = make_account("Test Received", root_type="Liability")
		item = make_item(income.name, received.name, is_stock_item=1)
		receipt = [{"item_code": item.name, "t_warehouse": "Stores", "qty": 5, "basic_rate": 10}]
		make_movement("Material Receipt", receipt).submit()
		stock = company_value("default_inventory_account")
		debit = [
			{"account": stock, "debit_in_account_currency": 30},
			{"account": self.equity.name, "credit_in_account_currency": 30},
		]
		credit = [
			{"account": stock, "credit_in_account_currency": 30},
			{"account": self.equity.name, "debit_in_account_currency": 30},
		]
		message = f"Account: {stock} can only be updated via Stock Transactions"
		with self.assertRaisesRegex(frappe.ValidationError, message):
			make_journal_entry(debit)

		# Posted while inventory is off, it puts the account out of step with the stock ledger.
		frappe.db.set_single_value("Books Accounting Settings", "enable_inventory", 0)
		make_journal_entry(debit).submit()
		frappe.db.set_single_value("Books Accounting Settings", "enable_inventory", 1)
		make_journal_entry(credit).submit()
		with self.assertRaisesRegex(frappe.ValidationError, message):
			make_journal_entry(credit)

	def test_a_receivable_or_payable_row_needs_a_party(self):
		receivable = make_account("Test Debtors", account_type="Receivable")
		message = (
			f"Row 1: Party Type and Party is required for Receivable / Payable account {receivable.name}"
		)
		with self.assertRaisesRegex(frappe.ValidationError, message):
			make_journal_entry(
				[
					{"account": receivable.name, "debit_in_account_currency": 40},
					{"account": self.equity.name, "credit_in_account_currency": 40},
				]
			)

	def test_totals_too_large_to_store_get_a_message(self):
		amount = 6 * 10**11
		with self.assertRaisesRegex(frappe.ValidationError, "Total Debit is too large"):
			make_journal_entry(
				[
					{"account": self.cash.name, "debit_in_account_currency": amount},
					{"account": self.cash.name, "debit_in_account_currency": amount},
					{"account": self.equity.name, "credit_in_account_currency": amount},
					{"account": self.equity.name, "credit_in_account_currency": amount},
				]
			)

	def test_preview_fills_the_default_series_without_saving(self):
		series = make_number_series("JournalEntry")
		frappe.db.set_single_value("Books Defaults", "journal_entry_number_series", series)
		journal_entry = frappe.new_doc("Books Journal Entry")
		entries = frappe.db.count("Books Journal Entry")

		journal_entry.preview()

		self.assertEqual(journal_entry.naming_series, series)
		self.assertEqual(frappe.db.count("Books Journal Entry"), entries)

	def test_number_series_cannot_change_after_insert(self):
		journal_entry = make_journal_entry(
			[
				{"account": self.cash.name, "debit_in_account_currency": 5},
				{"account": self.equity.name, "credit_in_account_currency": 5},
			]
		)
		journal_entry.naming_series = make_number_series("JournalEntry")
		self.assertRaises(frappe.CannotChangeConstantError, journal_entry.save)

	def test_preview_balances_the_entry_on_its_first_row_without_amounts(self):
		bank = make_account("Test Bank")
		journal_entry = frappe.new_doc("Books Journal Entry")
		journal_entry.extend(
			"accounts",
			[
				{"account": self.cash.name, "debit_in_account_currency": 100},
				{"account": self.equity.name, "credit_in_account_currency": 30},
				{"account": bank.name},
				{"account": self.equity.name},
			],
		)

		journal_entry.preview()

		amounts = [(_debit(row), _credit(row)) for row in journal_entry.accounts]
		self.assertEqual(amounts, [(100, 0), (0, 30), (0, 70), (0, 0)])

	def test_preview_keeps_a_chosen_series(self):
		journal_entry = frappe.new_doc("Books Journal Entry", naming_series="JV-")
		journal_entry.preview()
		self.assertEqual(journal_entry.naming_series, "JV-")

	def test_preview_needs_the_right_to_make_journal_entries(self):
		journal_entry = frappe.new_doc("Books Journal Entry")
		with (
			self.set_user(ensure_user(READ_ONLY_USER, "Books User")),
			self.assertRaises(frappe.PermissionError),
		):
			journal_entry.preview()

	def test_the_client_copy_submits_and_cancels_through_run_doc_method(self):
		journal_entry = make_journal_entry(
			[
				{"account": self.cash.name, "debit_in_account_currency": 5},
				{"account": self.equity.name, "credit_in_account_currency": 5},
			]
		)
		set_request(method="POST", path="/api/v2/method/run_doc_method")
		for method, docstatus in (("submit", 1), ("cancel", 2)):
			# /books sends the DocType's fields, and the stamps Frappe compares.
			document = client_copy(journal_entry)
			run_doc_method(method, document)
			journal_entry.reload()
			self.assertEqual(journal_entry.docstatus, docstatus)

		draft = make_journal_entry(
			[
				{"account": self.cash.name, "debit_in_account_currency": 5},
				{"account": self.equity.name, "credit_in_account_currency": 5},
			]
		)
		without_creation = client_copy(draft)
		without_creation.pop("creation")
		with self.assertRaises(frappe.CannotChangeConstantError):
			run_doc_method("submit", without_creation)


def client_copy(doc):
	values = field_values(doc)
	values["accounts"] = [{**field_values(row), "name": row.name} for row in doc.accounts]
	stamps = {key: str(doc.get(key)) for key in ("modified", "creation")}
	standard = {"name": doc.name, "owner": doc.owner, "docstatus": doc.docstatus, "doctype": doc.doctype}
	return {**values, **stamps, **standard}


def field_values(doc):
	return {df.fieldname: doc.get(df.fieldname) for df in doc.meta.fields if df.fieldtype != "Section Break"}


def _debit(row):
	return as_decimal(row.debit_in_account_currency)


def _credit(row):
	return as_decimal(row.credit_in_account_currency)


def make_journal_entry(accounts):
	return frappe.get_doc(
		{
			"doctype": "Books Journal Entry",
			"posting_date": nowdate(),
			"accounts": accounts,
		}
	).insert()
