# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from decimal import Decimal

import frappe
from frappe.api.v2 import run_doc_method
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, now_datetime, set_request

from frappe_books.commerce import pricing
from frappe_books.commerce.pos import any_open_shift, open_shift_name, pos_profile
from frappe_books.frappe_books.doctype.books_pos_opening_shift.books_pos_opening_shift import (
	get_open_shift,
	get_pos_profile,
)
from frappe_books.tests.accounting import ensure_user, ledger_entries, make_account, root_group, unique_name


class IntegrationTestBooksPosOpeningShift(IntegrationTestCase):
	def setUp(self):
		self.counter = set_pos_accounts()

	def test_submitted_shift_is_open_and_posts_float(self):
		shift = open_shift(100)

		self.assertEqual(open_shift_name(), shift.name)
		self.assertEqual(get_open_shift(), shift.name)
		entries = ledger_entries("Books Journal Entry", shift.journal_entry)
		self.assertEqual(debits(entries, self.counter), Decimal("100"))
		self.assertEqual(credits(entries, "Cash"), Decimal("100"))

	def test_without_denominations_a_shift_opens_with_the_typed_cash(self):
		draft = make_opening_shift(0)
		draft.opening_amounts[0].amount = 50

		draft.preview()
		draft.insert().submit()

		self.assertEqual(draft.opening_amounts[0].amount, 50)
		entries = ledger_entries("Books Journal Entry", draft.journal_entry)
		self.assertEqual(debits(entries, self.counter), Decimal("50"))
		self.assertEqual(credits(entries, "Cash"), Decimal("50"))

	def test_shift_is_dated_when_it_opens(self):
		draft = make_opening_shift(0)
		draft.opening_date = add_days(now_datetime(), -1)
		draft.insert()
		self.assertEqual(getdate(draft.opening_date), getdate(add_days(now_datetime(), -1)))

		draft.submit()

		self.assertEqual(getdate(draft.reload().opening_date), getdate(now_datetime()))

	def test_opening_cash_cannot_be_negative(self):
		shift = make_opening_shift(100)
		shift.opening_cash[0].count = -1

		self.assertRaisesRegex(
			frappe.ValidationError, "Opening Cash Amount can not be negative.", shift.insert
		)

	def test_a_shift_needs_the_counter_cash_account(self):
		frappe.db.set_single_value("Books Pos Settings", "cash_account", None)

		message = "POS Counter Cash Account is not set. Please set it on POS Settings"
		self.assertRaisesRegex(frappe.ValidationError, message, open_shift, 0)

	def test_preview_fills_the_cash_amount_with_the_counted_cash(self):
		draft = make_opening_shift(0)
		draft.opening_cash = []
		draft.append("opening_cash", {"denomination": 50, "count": 3})

		draft.preview()

		self.assertIsNone(draft.name)
		self.assertEqual([row.amount for row in draft.opening_amounts], [150, 0])

	def test_preview_lists_every_payment_method_once(self):
		draft = frappe.new_doc("Books Pos Opening Shift")

		draft.preview()
		draft.preview()

		methods = frappe.get_all("Books Payment Method", pluck="name")
		self.assertCountEqual([row.payment_method for row in draft.opening_amounts], methods)
		self.assertEqual({row.amount for row in draft.opening_amounts}, {0})

	def test_preview_needs_the_right_to_open_a_shift(self):
		with self.set_user(ensure_user("books-pos-shift-preview-stranger@example.com")):
			self.assertRaises(frappe.PermissionError, make_opening_shift(100).preview)

	def test_draft_shift_is_not_open(self):
		make_opening_shift(100).insert()

		self.assertIsNone(open_shift_name())

	def test_a_user_can_have_only_one_open_shift(self):
		open_shift(0)

		with self.assertRaisesRegex(frappe.ValidationError, "already has an open POS shift"):
			open_shift(0)

	def test_a_refused_second_shift_leaves_no_draft(self):
		open_shift(0)
		drafts = frappe.db.count("Books Pos Opening Shift", {"docstatus": 0})

		self.assertRaisesRegex(
			frappe.ValidationError, "already has an open POS shift", make_opening_shift(0).insert
		)
		self.assertEqual(frappe.db.count("Books Pos Opening Shift", {"docstatus": 0}), drafts)

	def test_each_cashier_opens_their_own_shift(self):
		mine = open_shift(0)

		with self.set_user(make_user("Books Cashier")):
			theirs = open_shift(0)
			self.assertEqual(get_open_shift(), theirs.name)

		self.assertEqual(get_open_shift(), mine.name)

	def test_a_cashier_previews_the_shift_they_open(self):
		set_request(method="POST", path="/api/v2/method/run_doc_method")
		with self.set_user(make_user("Books Cashier")):
			# The POS sends the new shift as the client has it, without an owner.
			run_doc_method("preview", {"doctype": "Books Pos Opening Shift", "__islocal": 1})

	def test_a_cashier_reads_only_their_own_shifts(self):
		mine = open_shift(0)

		with self.set_user(make_user("Books Cashier")):
			self.assertFalse(frappe.has_permission(mine.doctype, "read", doc=mine.name))

	def test_a_shift_sells_with_the_profile_it_names(self):
		frappe.db.set_single_value("Books Pos Settings", "pos_profile", None)
		profile = make_profile(can_change_rate=0)
		draft = make_opening_shift(0)
		draft.pos_profile = profile
		draft.insert().submit()

		self.assertEqual((pos_profile(), get_pos_profile()), (profile, profile))
		self.assertEqual(pricing.pos_setting("can_change_rate"), 0)
		with self.set_user(make_user("Books Cashier")):
			self.assertFalse(pos_profile())
			self.assertEqual(pricing.pos_setting("can_change_rate"), 1)

	def test_a_new_shift_takes_the_profile_of_pos_settings(self):
		profile = make_profile()
		frappe.db.set_single_value("Books Pos Settings", "pos_profile", profile)
		draft = frappe.new_doc("Books Pos Opening Shift")

		draft.preview()

		self.assertEqual(draft.pos_profile, profile)

	def test_submitted_shift_cannot_be_edited_or_deleted(self):
		shift = open_shift(100)

		shift.opening_date = now_datetime()
		self.assertRaises(frappe.UpdateAfterSubmitError, shift.save)
		self.assertRaises(frappe.ValidationError, frappe.delete_doc, shift.doctype, shift.name)

	def test_cancel_reverses_float_and_closes_shift(self):
		shift = open_shift(100)

		shift.cancel()

		self.assertIsNone(open_shift_name())
		self.assertEqual(frappe.db.get_value("Books Journal Entry", shift.journal_entry, "docstatus"), 2)

	def test_point_of_sale_cannot_be_disabled_while_shift_is_open(self):
		settings = frappe.get_single("Books Inventory Settings")
		settings.enable_point_of_sale = 1
		settings.save()
		open_shift(0)

		settings.enable_point_of_sale = 0
		self.assertRaisesRegex(frappe.ValidationError, "Close the open POS shifts", settings.save)

	def test_point_of_sale_stays_on_while_another_user_has_a_shift_open(self):
		settings = frappe.get_single("Books Inventory Settings")
		settings.enable_point_of_sale = 1
		settings.save()
		with self.set_user(make_user("Books Cashier")):
			open_shift(0)

		settings.enable_point_of_sale = 0
		self.assertRaisesRegex(frappe.ValidationError, "Close the open POS shifts", settings.save)

	def test_open_shift_is_read_with_shift_permission(self):
		open_shift(0)

		with self.set_user(ensure_user("books-pos-shift-no-role@example.com")):
			self.assertRaises(frappe.PermissionError, get_open_shift)

	def test_books_user_cancels_shift_others_cannot(self):
		shift = open_shift(0)

		with self.set_user(ensure_user("books-pos-shift-no-role@example.com")):
			self.assertRaises(frappe.PermissionError, frappe.get_doc(shift.doctype, shift.name).cancel)
		with self.set_user(make_user("Books User")):
			frappe.get_doc(shift.doctype, shift.name).cancel()
		self.assertEqual(shift.db_get("docstatus"), 2)


def set_pos_accounts():
	"""Configure POS accounts and start without an open shift, as tests in a class share one transaction."""
	while shift := any_open_shift():
		frappe.get_doc({"doctype": "Books Pos Closing Shift", "opening_shift": shift}).insert().submit()
	counter = make_account("POS Counter", account_type="Cash")
	write_off = make_account("POS Write Off", root_type="Expense", account_type="Expense Account")
	frappe.db.set_single_value(
		"Books Pos Settings",
		{
			"cash_account": counter.name,
			"write_off_account": write_off.name,
			"default_account": counter.name,
			"can_change_rate": 1,
			"can_edit_discount": 1,
		},
	)
	if not frappe.db.exists("Books Account", "Cash"):
		frappe.get_doc(
			{
				"doctype": "Books Account",
				"account_name": "Cash",
				"parent_books_account": root_group("Asset"),
				"account_type": "Cash",
			}
		).insert()
	return counter.name


def start_pos_shift():
	"""Configure POS accounts and open an empty shift, as POS invoices need one."""
	set_pos_accounts()
	return open_shift(0)


def make_opening_shift(cash):
	return frappe.get_doc(
		{
			"doctype": "Books Pos Opening Shift",
			"opening_date": now_datetime(),
			"opening_cash": [{"denomination": cash, "count": 1}] if cash else [],
			"opening_amounts": [
				{"payment_method": "Cash", "amount": cash},
				{"payment_method": "Bank", "amount": 0},
			],
		}
	)


def open_shift(cash):
	shift = make_opening_shift(cash).insert()
	shift.submit()
	return shift


def make_profile(**values):
	return (
		frappe.get_doc(
			{
				"doctype": "Books Pos Profile",
				"name": unique_name("POS Profile"),
				"inventory": "Stores",
				**values,
			}
		)
		.insert()
		.name
	)


def make_user(role):
	return (
		frappe.get_doc(
			{
				"doctype": "User",
				"email": f"{frappe.generate_hash(length=8)}@example.com",
				"first_name": unique_name("POS"),
				"roles": [{"role": role}],
			}
		)
		.insert()
		.name
	)


def debits(entries, account):
	return sum(Decimal(str(row.debit or 0)) for row in entries if row.account == account)


def credits(entries, account):
	return sum(Decimal(str(row.credit or 0)) for row in entries if row.account == account)
