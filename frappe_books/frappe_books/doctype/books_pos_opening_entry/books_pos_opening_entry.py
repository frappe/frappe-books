# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import get_fullname, now_datetime

from frappe_books.accounting.money import as_decimal, rounded, sum_decimal
from frappe_books.commerce.pos import (
	cancel_cash_journal,
	cash_account,
	cash_total,
	is_cash_method,
	is_open_shift,
	latest_shift,
	lock_pos_settings,
	make_cash_journal,
	open_shift_name,
	pos_profile,
	transacted_amounts,
	validate_cash_rows,
)
from frappe_books.permissions import check_preview_permission
from frappe_books.status import StatusMixin


class BooksPOSOpeningEntry(StatusMixin, Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from frappe_books.frappe_books.doctype.books_opening_cash.books_opening_cash import BooksOpeningCash
		from frappe_books.frappe_books.doctype.books_pos_opening_entry_detail.books_pos_opening_entry_detail import (
			BooksPOSOpeningEntryDetail,
		)

		amended_from: DF.Link | None
		balance_details: DF.Table[BooksPOSOpeningEntryDetail]
		company: DF.Link | None
		journal_entry: DF.Link | None
		opening_cash: DF.Table[BooksOpeningCash]
		period_start_date: DF.Datetime
		pos_profile: DF.Link | None
		status: DF.Literal["Draft", "Open", "Closed", "Cancelled"]
	# end: auto-generated types

	_DOCTYPE_NAME = "Books POS Opening Entry"

	def validate(self):
		if self._action == "submit" or not self.period_start_date:
			# The shift opens when it is submitted, as its closing shift closes it.
			self.period_start_date = now_datetime()
		self.set_pos_profile()
		self.validate_no_open_shift()
		if cash_total(self.opening_cash) < 0:
			frappe.throw(_("Opening Cash Amount can not be negative."))
		validate_cash_rows(self.opening_cash)
		self.validate_opening_amounts()
		if self.opening_cash and self.get_cash_amount() != cash_total(self.opening_cash):
			frappe.throw(_("Opening Cash amount must equal the denomination total."))

	@frappe.whitelist()
	def preview(self):
		"""Fill the start date, the cash count, a row per mode of payment and the opening cash amount, without saving."""
		check_preview_permission(self)
		self.period_start_date = self.period_start_date or now_datetime()
		self.set_pos_profile()
		self.set_opening_cash()
		self.set_balance_details()
		self.set_opening_cash_amount()

	def set_pos_profile(self):
		"""A shift sells with the profile POS Settings names, unless the cashier picks another."""
		if not self.pos_profile:
			self.pos_profile = frappe.db.get_single_value("Books POS Settings", "pos_profile")

	def set_opening_cash(self):
		"""Start a count at zero of each denomination the site counts cash in."""
		if self.opening_cash:
			return
		denominations = frappe.get_all(
			"Books Default Cash Denominations",
			filters={"parent": "Books Defaults", "parenttype": "Books Defaults"},
			pluck="denomination",
			order_by="idx",
		)
		self.set("opening_cash", [{"denomination": value, "count": 0} for value in denominations])

	def set_balance_details(self):
		"""A new shift lists every mode of payment, as the POS takes them all."""
		if self.balance_details:
			return
		for mode in frappe.get_all("Books Mode of Payment", pluck="name", order_by="creation desc"):
			self.append("balance_details", {"mode_of_payment": mode, "opening_amount": 0})

	def set_opening_cash_amount(self):
		"""The counted cash, if any, is the first cash method's opening amount."""
		if not self.opening_cash:
			return
		cash_row = next((row for row in self.balance_details if is_cash_method(row.mode_of_payment)), None)
		if cash_row:
			cash_row.opening_amount = cash_total(self.opening_cash)

	def before_submit(self):
		lock_pos_settings()
		self.validate_no_open_shift(for_update=True)

	def validate_no_open_shift(self, for_update=False):
		"""A cashier has one open shift at a time; a draft of another would only linger.

		A submit reads `for_update`, under the POS Settings lock and in the order a closing's cancel locks: the
		cashier's shifts, then the closing. A locking read sees the shifts opened or closed after this request's
		first read. A save reads plainly, so it waits on no lock."""
		if for_update:
			shift = latest_shift(self.owner)
			is_open = bool(shift) and is_open_shift(shift)
		else:
			is_open = bool(open_shift_name(self.owner))
		if is_open:
			frappe.throw(_("{0} already has an open POS shift.").format(get_fullname(self.owner)))

	def on_submit(self):
		total = self.get_cash_amount()
		counter = frappe.db.get_single_value("Books POS Settings", "cash_account")
		journal = make_cash_journal(
			self.period_start_date,
			[(counter, total, 0), (cash_account(), 0, total)],
			_("POS opening shift {0}").format(self.name),
		)
		self.db_set("journal_entry", journal)

	def before_cancel(self):
		"""Only a closing clears an open shift's payments from the counter. A closed shift's closing blocks this."""
		if open_shift_name(self.owner) == self.name and transacted_amounts(
			self.period_start_date, now_datetime(), self.owner
		):
			frappe.throw(_("POS shift {0} has taken payments. Close it instead.").format(self.name))

	def on_cancel(self):
		cancel_cash_journal(self.journal_entry)

	def get_cash_amount(self):
		"""The cash the shift opens with: counted, or typed when the site sets no denominations."""
		return rounded(
			sum_decimal(
				row.opening_amount for row in self.balance_details if is_cash_method(row.mode_of_payment)
			)
		)

	def validate_opening_amounts(self):
		methods = set()
		for row in self.balance_details:
			if row.mode_of_payment in methods:
				frappe.throw(_("Payment method {0} is listed more than once.").format(row.mode_of_payment))
			if as_decimal(row.opening_amount) < 0:
				frappe.throw(_("POS amounts cannot be negative."))
			methods.add(row.mode_of_payment)


@frappe.whitelist()
def get_open_shift() -> str | None:
	"""Return the name of the user's open POS shift, if there is one."""
	frappe.has_permission("Books POS Opening Entry", "read", throw=True)
	return open_shift_name()


@frappe.whitelist()
def get_pos_profile() -> str | None:
	"""Return the POS profile the user's sales use."""
	frappe.has_permission("Books POS Profile", "read", throw=True)
	return pos_profile()
