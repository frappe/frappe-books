# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, now_datetime

from frappe_books.accounting.returns import map_return
from frappe_books.commerce.pos import open_shift_name, transacted_amounts
from frappe_books.frappe_books.doctype.books_pos_opening_shift.test_books_pos_opening_shift import (
	credits,
	debits,
	make_opening_shift,
	make_profile,
	make_user,
	open_shift,
	set_pos_accounts,
)
from frappe_books.frappe_books.doctype.books_sales_invoice.books_sales_invoice import pay_pos_invoice
from frappe_books.patches import mark_payments_counted_by_pos_closings, set_pos_shift_details
from frappe_books.tests.accounting import (
	ledger_entries,
	make_account,
	make_invoice,
	make_item,
	make_party,
	unique_name,
)


class IntegrationTestBooksPosClosingShift(IntegrationTestCase):
	def setUp(self):
		self.counter = set_pos_accounts()
		frappe.db.set_single_value("Books Pos Settings", "pos_profile", None)
		self.write_off = frappe.db.get_single_value("Books Pos Settings", "write_off_account")
		self.receivable = make_account("POS Receivable", account_type="Receivable")
		self.party = make_party(self.receivable.name)

	def test_closing_reconciles_cash_and_closes_shift(self):
		opening = open_shift(100)

		closing = close_shift(opening, 100)

		cash_row = cash_amounts(closing)
		self.assertEqual(cash_row.expected_amount, 100)
		self.assertEqual(cash_row.difference_amount, 0)
		self.assertIsNone(open_shift_name())
		entries = ledger_entries("Books Journal Entry", closing.journal_entry)
		self.assertEqual(debits(entries, "Cash"), Decimal("100"))
		self.assertEqual(credits(entries, self.counter), Decimal("100"))

	def test_cash_shortage_is_written_off_from_counter(self):
		closing = close_shift(open_shift(100), 90)

		entries = ledger_entries("Books Journal Entry", closing.journal_entry)
		self.assertEqual(debits(entries, "Cash"), Decimal("90"))
		self.assertEqual(debits(entries, self.write_off), Decimal("10"))
		self.assertEqual(credits(entries, self.counter), Decimal("100"))

	def test_cash_overage_is_written_back_from_counter(self):
		closing = close_shift(open_shift(100), 110)

		entries = ledger_entries("Books Journal Entry", closing.journal_entry)
		self.assertEqual(debits(entries, "Cash"), Decimal("110"))
		self.assertEqual(credits(entries, self.counter), Decimal("100"))
		self.assertEqual(credits(entries, self.write_off), Decimal("10"))

	def test_cash_found_without_expected_cash_is_posted(self):
		closing = close_shift(open_shift(0), 5)

		entries = ledger_entries("Books Journal Entry", closing.journal_entry)
		self.assertEqual(debits(entries, "Cash"), Decimal("5"))
		self.assertEqual(credits(entries, self.write_off), Decimal("5"))

	def test_a_counter_that_is_the_cash_account_posts_only_the_difference(self):
		frappe.db.set_single_value("Books Pos Settings", "cash_account", "Cash")
		opening = open_shift(100)
		self.assertIsNone(opening.journal_entry)

		closing = close_shift(opening, 90)

		entries = ledger_entries("Books Journal Entry", closing.journal_entry)
		self.assertEqual((debits(entries, "Cash"), credits(entries, "Cash")), (0, Decimal("10")))
		self.assertEqual(debits(entries, self.write_off), Decimal("10"))

	def test_closing_counts_sales_made_after_its_draft_was_saved(self):
		draft = make_closing_shift(open_shift(100), 280).insert()
		invoice = self._pos_invoice()
		self._cash_payment([invoice]).submit()

		draft.submit()

		self.assertEqual(invoice.base_grand_total, 180)
		self.assertEqual(cash_amounts(draft).expected_amount, 280)
		self.assertEqual(cash_amounts(draft).difference_amount, 0)

	def test_a_shift_counts_cash_taken_for_a_sale_of_an_earlier_shift(self):
		earlier = open_shift(0)
		invoice = self._pos_invoice()
		close_shift(earlier, 0)
		later = open_shift(100)
		pay_pos_invoice(invoice.name, [{"payment_method": "Cash", "amount": invoice.base_grand_total}])

		closing = close_shift(later, 280)

		self.assertEqual(
			(cash_amounts(closing).expected_amount, cash_amounts(closing).difference_amount), (280, 0)
		)
		entries = ledger_entries("Books Journal Entry", closing.journal_entry)
		self.assertEqual(credits(entries, self.counter), Decimal("280"))
		self.assertFalse(debits(entries, self.write_off) or credits(entries, self.write_off))

	def test_a_refund_in_the_shift_lowers_the_expected_cash(self):
		opening = open_shift(100)
		invoice = self._pos_invoice()
		self._cash_payment([invoice]).submit()
		refund = map_return(invoice.doctype, invoice.name)
		refund.append("payments", {"payment_method": "Cash", "amount": invoice.base_grand_total})
		refund.insert().submit()

		closing = close_shift(opening, 100)

		self.assertEqual(
			(cash_amounts(closing).expected_amount, cash_amounts(closing).difference_amount), (100, 0)
		)

	def test_shift_cannot_be_closed_twice(self):
		opening = open_shift(100)
		close_shift(opening, 100)

		with self.assertRaisesRegex(frappe.ValidationError, "is not open"):
			close_shift(opening, 100)

	def test_cancelled_closing_reopens_shift_and_reverses_cash(self):
		opening = open_shift(100)
		closing = close_shift(opening, 100)

		closing.cancel()

		self.assertEqual(open_shift_name(), opening.name)
		self.assertEqual(frappe.db.get_value("Books Journal Entry", closing.journal_entry, "docstatus"), 2)
		close_shift(opening, 100)
		self.assertIsNone(open_shift_name())

	def test_closing_cannot_reopen_shift_while_another_is_open(self):
		closing = close_shift(open_shift(0), 0)
		open_shift(0)

		self.assertRaisesRegex(frappe.ValidationError, "before reopening", closing.cancel)

	def test_only_the_latest_shift_can_be_reopened(self):
		earlier = close_shift(open_shift(0), 0)
		close_shift(open_shift(0), 0)

		self.assertRaisesRegex(frappe.ValidationError, "Only the latest shift", earlier.cancel)

	def test_opening_shift_with_closing_cannot_be_cancelled(self):
		opening = open_shift(0)
		close_shift(opening, 0)

		self.assertRaises(frappe.LinkExistsError, frappe.get_doc(opening.doctype, opening.name).cancel)

	def test_an_open_shift_that_took_payments_cannot_be_cancelled(self):
		opening = open_shift(100)
		invoice = self._pos_invoice()
		pay_pos_invoice(invoice.name, [{"payment_method": "Cash", "amount": invoice.base_grand_total}])

		self.assertRaisesRegex(frappe.ValidationError, "has taken payments", opening.cancel)
		close_shift(opening, 100 + invoice.base_grand_total).cancel()
		self.assertRaisesRegex(frappe.ValidationError, "has taken payments", opening.reload().cancel)

	def test_a_payment_a_closed_shift_counted_cannot_be_cancelled(self):
		opening = open_shift(0)
		invoice = self._pos_invoice()
		[name] = pay_pos_invoice(
			invoice.name, [{"payment_method": "Cash", "amount": invoice.base_grand_total}]
		)
		closing = close_shift(opening, invoice.base_grand_total)
		payment = frappe.get_doc("Books Payment", name)

		self.assertRaisesRegex(frappe.ValidationError, f"closing {closing.name} has counted", payment.cancel)
		closing.cancel()
		payment.reload().cancel()
		self.assertEqual(payment.db_get("docstatus"), 2)

	def test_the_patch_marks_the_payments_a_closing_counted_before_the_upgrade(self):
		opening = open_shift(0)
		invoice, later = self._pos_invoice(), self._pos_invoice()
		[counted] = pay_pos_invoice(
			invoice.name, [{"payment_method": "Cash", "amount": invoice.base_grand_total}]
		)
		closing = close_shift(opening, invoice.base_grand_total)
		open_shift(0)
		[uncounted] = pay_pos_invoice(
			later.name, [{"payment_method": "Cash", "amount": later.base_grand_total}]
		)
		frappe.db.set_value("Books Payment", counted, "pos_closing_shift", None)

		mark_payments_counted_by_pos_closings.execute()

		self.assertEqual(frappe.db.get_value("Books Payment", counted, "pos_closing_shift"), closing.name)
		self.assertIsNone(frappe.db.get_value("Books Payment", uncounted, "pos_closing_shift"))

	def test_a_payment_submitted_after_its_shift_closed_can_be_cancelled(self):
		opening = open_shift(0)
		payment = self._cash_payment([self._pos_invoice()])
		closing = close_shift(opening, 0)

		payment.payment_account = make_account("Till", account_type="Cash").name
		payment.submit()
		payment.cancel()

		self.assertEqual(cash_amounts(closing).expected_amount, 0)
		self.assertEqual(payment.db_get("docstatus"), 2)

	def test_preview_fills_the_open_shift_amounts_without_saving(self):
		opening = open_shift(100)
		invoice = self._pos_invoice()
		self._cash_payment([invoice]).submit()
		draft = frappe.get_doc({"doctype": "Books Pos Closing Shift"})

		draft.preview()

		self.assertIsNone(draft.name)
		self.assertEqual(draft.opening_shift, opening.name)
		cash_row = cash_amounts(draft)
		self.assertEqual(cash_row.opening_amount, 100)
		self.assertEqual(cash_row.expected_amount, 100 + invoice.base_grand_total)
		# The count starts from the opening one, so only the cash taken since is missing.
		self.assertEqual([(row.denomination, row.count) for row in draft.closing_cash], [(100, 1)])
		self.assertEqual(cash_row.difference_amount, -invoice.base_grand_total)

	def test_preview_keeps_the_counted_rows_it_was_sent(self):
		open_shift(100)
		draft = frappe.get_doc(
			{
				"doctype": "Books Pos Closing Shift",
				"closing_cash": [{"denomination": 90, "count": 1}],
				"closing_amounts": [
					{"name": "counted-bank", "payment_method": "Bank", "closing_amount": 5},
					{"name": "counted-cash", "payment_method": "Cash", "closing_amount": 0},
				],
			}
		)

		draft.preview()

		rows = [(row.name, row.idx, row.payment_method) for row in draft.closing_amounts]
		self.assertEqual(rows, [("counted-cash", 1, "Cash"), ("counted-bank", 2, "Bank")])
		self.assertEqual(cash_amounts(draft).difference_amount, -10)
		self.assertEqual(draft.closing_amounts[1].difference_amount, 5)

	def test_without_denominations_a_shift_closes_with_the_typed_cash(self):
		opening = make_opening_shift(0)
		opening.opening_amounts[0].amount = 100
		opening.insert().submit()
		closing = make_closing_shift(opening, 0)
		cash_amounts(closing).closing_amount = 90

		closing.preview()
		closing.insert().submit()

		self.assertEqual(cash_amounts(closing).closing_amount, 90)
		self.assertEqual(cash_amounts(closing).difference_amount, -10)
		entries = ledger_entries("Books Journal Entry", closing.journal_entry)
		self.assertEqual(debits(entries, "Cash"), Decimal("90"))
		self.assertEqual(debits(entries, self.write_off), Decimal("10"))
		self.assertEqual(credits(entries, self.counter), Decimal("100"))

	def test_preview_shares_the_counted_cash_among_the_cash_methods(self):
		petty = frappe.get_doc(
			{"doctype": "Books Payment Method", "name": unique_name("Petty Cash"), "type": "Cash"}
		).insert()
		opening = frappe.get_doc(
			{
				"doctype": "Books Pos Opening Shift",
				"opening_cash": [{"denomination": 100, "count": 1}],
				"opening_amounts": [
					{"payment_method": "Cash", "amount": 60},
					{"payment_method": petty.name, "amount": 40},
				],
			}
		).insert()
		opening.submit()

		shares = []
		for counted in (130, 50):
			draft = frappe.get_doc(
				{
					"doctype": "Books Pos Closing Shift",
					"closing_cash": [{"denomination": counted, "count": 1}],
				}
			)
			draft.preview()
			shares.append([(row.closing_amount, row.difference_amount) for row in draft.closing_amounts])

		# Each takes up to what it expects; the first also takes the surplus.
		self.assertEqual(shares, [[(90, 30), (40, 0)], [(50, -10), (0, -40)]])

	def test_a_cashier_closes_only_the_payments_they_took(self):
		open_shift(0)
		start = now_datetime()
		invoice = self._pos_invoice()
		self._cash_payment([invoice]).submit()
		cashier = make_user("Books Cashier")
		with self.set_user(cashier):
			closing = close_shift(open_shift(50), 50)

		self.assertEqual(cash_amounts(closing).expected_amount, 50)
		self.assertEqual(transacted_amounts(start, add_days(now_datetime(), 1), cashier), {})
		self.assertEqual(
			transacted_amounts(start, add_days(now_datetime(), 1), frappe.session.user),
			{"Cash": invoice.base_grand_total},
		)

	def test_a_cashier_cannot_close_another_users_shift(self):
		opening = open_shift(0)

		with self.set_user(make_user("Books Cashier")):
			self.assertRaises(frappe.PermissionError, make_closing_shift(opening, 0).insert)

	def test_preview_without_an_open_shift_leaves_the_shift_to_pick(self):
		draft = frappe.get_doc({"doctype": "Books Pos Closing Shift"})

		draft.preview()

		self.assertIsNone(draft.opening_shift)
		self.assertRaisesRegex(frappe.ValidationError, "no open POS shift", draft.insert)

	def test_a_manager_closes_a_cashiers_shift(self):
		cashier = make_user("Books Cashier")
		with self.set_user(cashier):
			opening = open_shift(50)

		with self.set_user(make_user("Books Manager")):
			draft = frappe.get_doc({"doctype": "Books Pos Closing Shift", "opening_shift": opening.name})
			draft.preview()
			closing = close_shift(opening, 50)

		self.assertEqual((draft.cashier, cash_amounts(draft).expected_amount), (cashier, 50))
		self.assertEqual((closing.cashier, closing.pos_profile), (cashier, opening.pos_profile))
		self.assertIsNone(open_shift_name(cashier))

	def test_a_shift_shows_whether_it_is_open(self):
		opening = make_opening_shift(0).insert()
		statuses = [opening.status]
		opening.submit()
		statuses.append(opening.status)
		closing = close_shift(opening, 0)
		statuses.append(opening.reload().status)
		closing.cancel()
		statuses.append(opening.reload().status)

		self.assertEqual(statuses, ["Saved", "Open", "Closed", "Open"])

	def test_the_patch_fills_the_details_of_existing_shifts(self):
		profile = make_profile()
		frappe.db.set_single_value("Books Pos Settings", "pos_profile", profile)
		closed = open_shift(0)
		closing = close_shift(closed, 0)
		still_open = open_shift(0)
		for shift in (closed, still_open):
			frappe.db.set_value(shift.doctype, shift.name, {"status": "Saved", "pos_profile": None})
		frappe.db.set_value(closing.doctype, closing.name, {"cashier": None, "pos_profile": None})

		set_pos_shift_details.execute()

		shifts = [
			frappe.db.get_value(s.doctype, s.name, ["status", "pos_profile"]) for s in (closed, still_open)
		]
		self.assertEqual(shifts, [("Closed", profile), ("Open", profile)])
		self.assertEqual(
			frappe.db.get_value(closing.doctype, closing.name, ["cashier", "pos_profile"]),
			(frappe.session.user, profile),
		)

	def test_payment_for_several_invoices_is_counted_once(self):
		open_shift(0)
		start = now_datetime()
		invoices = [self._pos_invoice(), self._pos_invoice()]
		self._cash_payment(invoices).submit()

		amounts = transacted_amounts(start, add_days(now_datetime(), 1), frappe.session.user)

		self.assertEqual(amounts["Cash"], sum(invoice.base_grand_total for invoice in invoices))

	def test_a_cash_difference_needs_the_write_off_account(self):
		opening = open_shift(100)
		frappe.db.set_single_value("Books Pos Settings", "write_off_account", None)

		message = "POS Write Off Account is not set. Please set it on POS Settings"
		self.assertRaisesRegex(frappe.ValidationError, message, close_shift, opening, 90)

	def test_a_closing_amount_cannot_be_negative(self):
		closing = make_closing_shift(open_shift(100), 100)
		closing.closing_amounts[1].closing_amount = -5

		self.assertRaisesRegex(
			frappe.ValidationError, "Closing Bank Amount can not be negative.", closing.insert
		)

	def test_every_cash_type_method_is_reconciled_through_the_counter(self):
		petty = frappe.get_doc(
			{"doctype": "Books Payment Method", "name": unique_name("Petty Cash"), "type": "Cash"}
		).insert()
		opening = frappe.get_doc(
			{
				"doctype": "Books Pos Opening Shift",
				"opening_cash": [{"denomination": 100, "count": 1}],
				"opening_amounts": [
					{"payment_method": "Cash", "amount": 60},
					{"payment_method": petty.name, "amount": 40},
				],
			}
		).insert()
		opening.submit()
		invoice = self._pos_invoice()
		pay_pos_invoice(invoice.name, [{"payment_method": petty.name, "amount": invoice.base_grand_total}])

		closing = make_closing_shift(opening, 280)
		closing.closing_amounts[0].closing_amount = 60
		closing.append("closing_amounts", {"payment_method": petty.name, "closing_amount": 220})
		closing.insert().submit()

		self.assertEqual([row.difference_amount for row in closing.closing_amounts], [0, 0])
		entries = frappe.get_all(
			"Books Ledger Entry", filters={"account": self.counter}, fields=["debit", "credit"]
		)
		self.assertEqual(sum(row.debit - row.credit for row in entries), 0)

	def test_a_method_the_shift_did_not_open_with_is_closed_too(self):
		opening = open_shift(0)
		petty = frappe.get_doc(
			{"doctype": "Books Payment Method", "name": unique_name("Petty Cash"), "type": "Cash"}
		).insert()
		invoice = self._pos_invoice()
		pay_pos_invoice(invoice.name, [{"payment_method": petty.name, "amount": invoice.base_grand_total}])

		closing = make_closing_shift(opening, 0)
		closing.append("closing_amounts", {"payment_method": petty.name, "closing_amount": 180})
		closing.insert().submit()

		amounts = [
			(row.payment_method, row.opening_amount, row.expected_amount, row.difference_amount)
			for row in closing.closing_amounts
		]
		self.assertEqual(amounts, [("Cash", 0, 0, 0), ("Bank", 0, 0, 0), (petty.name, 0, 180, 0)])
		entries = frappe.get_all(
			"Books Ledger Entry", filters={"account": self.counter}, fields=["debit", "credit"]
		)
		self.assertEqual(sum(row.debit - row.credit for row in entries), 0)

	def _pos_invoice(self):
		income = make_account("POS Income", root_type="Income", account_type="Income Account")
		expense = make_account("POS Expense", root_type="Expense", account_type="Expense Account")
		frappe.db.set_single_value("Books Accounting Settings", "discount_account", expense.name)
		item = make_item(income.name, expense.name)
		invoice = make_invoice(
			"Books Sales Invoice", self.party.name, self.receivable.name, item.name, income.name, is_pos=1
		)
		invoice.submit()
		return invoice

	def _cash_payment(self, invoices):
		return frappe.get_doc(
			{
				"doctype": "Books Payment",
				"party": self.party.name,
				"date": now_datetime(),
				"payment_type": "Receive",
				"account": self.receivable.name,
				"payment_account": self.counter,
				"payment_method": "Cash",
				"amount": sum(invoice.base_grand_total for invoice in invoices),
				"payment_references": [
					{
						"reference_type": invoice.doctype,
						"reference_name": invoice.name,
						"amount": invoice.base_grand_total,
					}
					for invoice in invoices
				],
			}
		).insert()


def close_shift(opening, counted_cash):
	shift = make_closing_shift(opening, counted_cash).insert()
	shift.submit()
	return shift


def make_closing_shift(opening, counted_cash):
	return frappe.get_doc(
		{
			"doctype": "Books Pos Closing Shift",
			"opening_shift": opening.name,
			"closing_date": now_datetime(),
			"closing_cash": [{"denomination": counted_cash, "count": 1}] if counted_cash else [],
			"closing_amounts": [
				{"payment_method": "Cash", "closing_amount": counted_cash},
				{"payment_method": "Bank", "closing_amount": 0},
			],
		}
	)


def cash_amounts(shift):
	return next(row for row in shift.closing_amounts if row.payment_method == "Cash")
