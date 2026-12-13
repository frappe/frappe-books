# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from decimal import Decimal

import frappe
from frappe.api.v2 import run_doc_method
from frappe.tests import IntegrationTestCase
from frappe.utils import flt, nowdate, set_request

from frappe_books.accounting.money import as_decimal, format_money
from frappe_books.frappe_books.doctype.books_stock_movement.test_books_stock_movement import make_movement
from frappe_books.tests.accounting import (
	ensure_user,
	ledger_entries,
	make_account,
	make_item,
	make_number_series,
	set_inventory_accounts,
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
				{"account": self.cash.name, "debit": 125.50},
				{"account": self.equity.name, "credit": 125.50},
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
				{"account": self.cash.name, "debit": 50},
				{"account": self.equity.name, "credit": 50},
			]
		)
		journal_entry.submit()
		journal_entry.cancel()

		entries = ledger_entries(journal_entry.doctype, journal_entry.name)
		self.assertEqual(len(entries), 4)
		self.assertEqual(sum(flt(entry.debit, 2) for entry in entries), 100)
		self.assertEqual(sum(flt(entry.credit, 2) for entry in entries), 100)
		self.assertEqual(sum(bool(entry.reverts) for entry in entries), 2)
		self.assertTrue(all(entry.reverted for entry in entries))

	def test_rejects_unbalanced_entry(self):
		journal_entry = frappe.get_doc(
			{
				"doctype": "Books Journal Entry",
				"posting_date": nowdate(),
				"accounts": [
					{"account": self.cash.name, "debit": 10},
					{"account": self.equity.name, "credit": 9},
				],
			}
		)
		self.assertRaises(frappe.ValidationError, journal_entry.insert)

	def test_unbalanced_error_shows_totals_as_money(self):
		journal_entry = frappe.get_doc(
			{
				"doctype": "Books Journal Entry",
				"posting_date": nowdate(),
				"accounts": [
					{"account": self.cash.name, "debit": "100.00000000000"},
					{"account": self.equity.name, "credit": "90.00000000000"},
				],
			}
		)
		with self.assertRaises(frappe.ValidationError) as raised:
			journal_entry.insert()

		self.assertEqual(
			str(raised.exception),
			f"Total debit {format_money(100)} must equal total credit {format_money(90)}.",
		)

	def test_fractional_amounts_balance(self):
		journal_entry = make_journal_entry(
			[
				{"account": self.cash.name, "debit": 0.1},
				{"account": self.cash.name, "debit": 0.2},
				{"account": self.equity.name, "credit": 0.3},
			]
		)
		journal_entry.submit()

		entries = ledger_entries(journal_entry.doctype, journal_entry.name)
		self.assertEqual(flt(sum(entry.debit for entry in entries), 2), 0.3)
		self.assertEqual(flt(sum(entry.credit for entry in entries), 2), 0.3)

	def test_posts_amounts_rounded_to_currency(self):
		journal_entry = make_journal_entry(
			[
				{"account": self.cash.name, "debit": 10.005},
				{"account": self.equity.name, "credit": 10.005},
			]
		)
		journal_entry.submit()

		entries = ledger_entries(journal_entry.doctype, journal_entry.name)
		self.assertEqual(sum(as_decimal(entry.debit) for entry in entries), Decimal("10.01"))
		self.assertEqual(sum(as_decimal(entry.credit) for entry in entries), Decimal("10.01"))

	def test_save_rounds_amounts_to_currency_before_balancing(self):
		journal_entry = make_journal_entry(
			[
				{"account": self.cash.name, "debit": 2.345},
				{"account": self.cash.name, "debit": 2.345},
				{"account": self.equity.name, "credit": 4.695},
			]
		)
		self.assertEqual([row.debit for row in journal_entry.accounts[:2]], [Decimal("2.35")] * 2)
		self.assertEqual(journal_entry.total_credit, Decimal("4.70"))

		journal_entry.accounts[2].credit = 4.69
		with self.assertRaisesRegex(frappe.ValidationError, "must equal total credit"):
			journal_entry.save()

	def test_an_amount_below_the_currency_unit_is_no_amount(self):
		with self.assertRaisesRegex(frappe.ValidationError, "either a debit or a credit"):
			make_journal_entry(
				[
					{"account": self.cash.name, "debit": 0.004},
					{"account": self.equity.name, "credit": 0.004},
				]
			)

	def test_a_journal_entry_posts_to_a_stock_account_only_to_correct_it(self):
		frappe.db.set_single_value("Books Accounting Settings", "enable_inventory", 1)
		stock = make_account("Test Stock", account_type="Stock").name
		received = make_account("Test Received", root_type="Liability").name
		set_inventory_accounts(stock, received, make_account("Test COGS", root_type="Expense").name)
		item = make_item(make_account("Test Income", root_type="Income").name, received, track_item=1)
		receipt = [{"item": item.name, "to_location": "Stores", "quantity": 5, "rate": 10}]
		make_movement("MaterialReceipt", receipt).submit()
		debit = [{"account": stock, "debit": 30}, {"account": self.equity.name, "credit": 30}]
		credit = [{"account": stock, "credit": 30}, {"account": self.equity.name, "debit": 30}]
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

	def test_totals_too_large_to_store_get_a_message(self):
		amount = 6 * 10**11
		with self.assertRaisesRegex(frappe.ValidationError, "Total Debit is too large"):
			make_journal_entry(
				[
					{"account": self.cash.name, "debit": amount},
					{"account": self.cash.name, "debit": amount},
					{"account": self.equity.name, "credit": amount},
					{"account": self.equity.name, "credit": amount},
				]
			)

	def test_preview_fills_the_default_series_without_saving(self):
		series = make_number_series("JournalEntry")
		frappe.db.set_single_value("Books Defaults", "journal_entry_number_series", series)
		journal_entry = frappe.new_doc("Books Journal Entry")
		entries = frappe.db.count("Books Journal Entry")

		journal_entry.preview()

		self.assertEqual(journal_entry.number_series, series)
		self.assertEqual(frappe.db.count("Books Journal Entry"), entries)

	def test_number_series_cannot_change_after_insert(self):
		journal_entry = make_journal_entry(
			[{"account": self.cash.name, "debit": 5}, {"account": self.equity.name, "credit": 5}]
		)
		journal_entry.number_series = make_number_series("JournalEntry")
		self.assertRaises(frappe.CannotChangeConstantError, journal_entry.save)

	def test_preview_balances_the_entry_on_its_first_row_without_amounts(self):
		bank = make_account("Test Bank")
		journal_entry = frappe.new_doc("Books Journal Entry")
		journal_entry.extend(
			"accounts",
			[
				{"account": self.cash.name, "debit": 100},
				{"account": self.equity.name, "credit": 30},
				{"account": bank.name},
				{"account": self.equity.name},
			],
		)

		journal_entry.preview()

		amounts = [(as_decimal(row.debit), as_decimal(row.credit)) for row in journal_entry.accounts]
		self.assertEqual(amounts, [(100, 0), (0, 30), (0, 70), (0, 0)])

	def test_preview_keeps_a_chosen_series(self):
		journal_entry = frappe.new_doc("Books Journal Entry", number_series="JV-")
		journal_entry.preview()
		self.assertEqual(journal_entry.number_series, "JV-")

	def test_preview_needs_the_right_to_make_journal_entries(self):
		journal_entry = frappe.new_doc("Books Journal Entry")
		with (
			self.set_user(ensure_user(READ_ONLY_USER, "Books User")),
			self.assertRaises(frappe.PermissionError),
		):
			journal_entry.preview()

	def test_the_client_copy_submits_and_cancels_through_run_doc_method(self):
		journal_entry = make_journal_entry(
			[{"account": self.cash.name, "debit": 5}, {"account": self.equity.name, "credit": 5}]
		)
		set_request(method="POST", path="/api/v2/method/run_doc_method")
		for method, docstatus in (("submit", 1), ("cancel", 2)):
			# /books sends the DocType's fields, and the stamps Frappe compares.
			document = client_copy(journal_entry)
			run_doc_method(method, document)
			journal_entry.reload()
			self.assertEqual(journal_entry.docstatus, docstatus)

		draft = make_journal_entry(
			[{"account": self.cash.name, "debit": 5}, {"account": self.equity.name, "credit": 5}]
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


def make_journal_entry(accounts):
	return frappe.get_doc(
		{
			"doctype": "Books Journal Entry",
			"posting_date": nowdate(),
			"accounts": accounts,
		}
	).insert()
