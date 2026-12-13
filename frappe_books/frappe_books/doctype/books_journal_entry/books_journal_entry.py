# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from frappe_books.accounting.ledger import (
	LedgerPosting,
	delete_entries,
	reverse_entries,
	throw_unbalanced,
	validate_leaf_accounts,
)
from frappe_books.accounting.money import as_decimal, rounded, sum_decimal, validate_number_sizes
from frappe_books.inventory.stock_posting import stock_account_balances
from frappe_books.permissions import check_preview_permission
from frappe_books.series import SeriesNamingMixin
from frappe_books.status import StatusMixin


class BooksJournalEntry(StatusMixin, SeriesNamingMixin, Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from frappe_books.frappe_books.doctype.books_journal_entry_account.books_journal_entry_account import (
			BooksJournalEntryAccount,
		)

		accounts: DF.Table[BooksJournalEntryAccount]
		amended_from: DF.Link | None
		attachment: DF.Attach | None
		entry_type: DF.Literal[
			"Journal Entry",
			"Bank Entry",
			"Cash Entry",
			"Credit Card Entry",
			"Debit Note",
			"Credit Note",
			"Contra Entry",
			"Excise Entry",
			"Write Off Entry",
			"Opening Entry",
			"Depreciation Entry",
		]
		number_series: DF.Link
		posting_date: DF.Date
		reference_date: DF.Date | None
		reference_number: DF.Data | None
		status: DF.Literal["Saved", "Submitted", "Cancelled"]
		total_credit: DF.Currency
		total_debit: DF.Currency
		user_remark: DF.Text | None
	# end: auto-generated types

	_DOCTYPE_NAME = "Books Journal Entry"

	@frappe.whitelist()
	def preview(self):
		"""Fill the values a save would fill, without saving, for the form to show them.

		The form also shows the amount that balances the entry on its first row without amounts.
		"""
		check_preview_permission(self)
		self.set_number_series()
		self.fill_balancing_amount()

	def fill_balancing_amount(self):
		"""Give the first row without amounts what balances the entry, as the Books app and ERPNext's form do."""
		row = next(
			(row for row in self.accounts if not (as_decimal(row.debit) or as_decimal(row.credit))), None
		)
		difference = rounded(
			sum_decimal(as_decimal(row.debit) - as_decimal(row.credit) for row in self.accounts)
		)
		if row and difference:
			row.set("credit" if difference > 0 else "debit", abs(difference))

	def validate(self):
		if len(self.accounts) < 2:
			frappe.throw(_("Journal entry requires at least two account rows."))
		validate_leaf_accounts({row.account for row in self.accounts})
		_validate_stock_accounts(self)
		validate_number_sizes(self)
		for row in self.accounts:
			_set_amounts(row)
			_validate_amounts(row)
		self.total_debit = sum((as_decimal(row.debit) for row in self.accounts), as_decimal(0))
		self.total_credit = sum((as_decimal(row.credit) for row in self.accounts), as_decimal(0))
		if self.total_debit == 0:
			frappe.throw(_("Journal entry total must be greater than zero."))
		if self.total_debit != self.total_credit:
			throw_unbalanced(self.total_debit, self.total_credit)

	def on_submit(self):
		posting = LedgerPosting(self)
		for row in self.accounts:
			posting.debit(row.account, row.debit)
			posting.credit(row.account, row.credit)
		posting.post()

	def on_cancel(self):
		reverse_entries(self)

	def on_trash(self):
		delete_entries(self)


def _validate_stock_accounts(doc):
	"""While inventory is on, a journal entry posts to a stock account only to correct a balance that disagrees
	with the stock ledger, as in ERPNext."""
	if not frappe.db.get_single_value("Books Accounting Settings", "enable_inventory"):
		return
	accounts = frappe.get_all(
		"Books Account",
		filters={"name": ["in", [row.account for row in doc.accounts]], "account_type": "Stock"},
		pluck="name",
	)
	for account in accounts:
		balance, stock_value = stock_account_balances(account, doc.posting_date)
		if balance == stock_value:
			frappe.throw(_("Account: {0} can only be updated via Stock Transactions").format(account))


def _set_amounts(row):
	"""Round the amounts to the currency, as the ledger posts them."""
	row.debit = rounded(row.debit)
	row.credit = rounded(row.credit)


def _validate_amounts(row):
	debit = as_decimal(row.debit)
	credit = as_decimal(row.credit)
	if debit < 0 or credit < 0:
		frappe.throw(_("Debit and credit amounts cannot be negative."))
	if (debit == 0) == (credit == 0):
		frappe.throw(_("Each account row must contain either a debit or a credit."))
