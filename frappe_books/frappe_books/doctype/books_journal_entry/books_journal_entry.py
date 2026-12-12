# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from frappe_books.accounting.accounts import PARTY_ACCOUNT_TYPES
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


class BooksJournalEntry(SeriesNamingMixin, Document):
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
		cheque_date: DF.Date | None
		cheque_no: DF.Data | None
		company: DF.Link | None
		naming_series: DF.Link
		posting_date: DF.Date
		total_credit: DF.Currency
		total_debit: DF.Currency
		user_remark: DF.SmallText | None
		voucher_type: DF.Literal[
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
		row = next((row for row in self.accounts if not (_debit(row) or _credit(row))), None)
		difference = rounded(sum_decimal(_debit(row) - _credit(row) for row in self.accounts))
		if row and difference:
			fieldname = "credit_in_account_currency" if difference > 0 else "debit_in_account_currency"
			row.set(fieldname, abs(difference))

	def validate(self):
		if len(self.accounts) < 2:
			frappe.throw(_("Journal entry requires at least two account rows."))
		accounts = validate_leaf_accounts({row.account for row in self.accounts})
		_validate_stock_accounts(self)
		for row in self.accounts:
			_set_amounts(row)
			_validate_amounts(row)
			_validate_party(row, accounts[row.account].account_type)
		self.total_debit = sum((as_decimal(row.debit) for row in self.accounts), as_decimal(0))
		self.total_credit = sum((as_decimal(row.credit) for row in self.accounts), as_decimal(0))
		validate_number_sizes(self)
		if self.total_debit == 0:
			frappe.throw(_("Journal entry total must be greater than zero."))
		if self.total_debit != self.total_credit:
			throw_unbalanced(self.total_debit, self.total_credit)

	def on_submit(self):
		posting = LedgerPosting(self)
		for row in self.accounts:
			posting.debit(row.account, row.debit, row.party, row.party_type)
			posting.credit(row.account, row.credit, row.party, row.party_type)
		posting.post()

	def on_cancel(self):
		reverse_entries(self)

	def on_trash(self):
		delete_entries(self)


def _validate_amounts(row):
	debit = as_decimal(row.debit_in_account_currency)
	credit = as_decimal(row.credit_in_account_currency)
	if debit < 0 or credit < 0:
		frappe.throw(_("Debit and credit amounts cannot be negative."))
	if (debit == 0) == (credit == 0):
		frappe.throw(_("Each account row must contain either a debit or a credit."))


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


def _validate_party(row, account_type):
	"""A receivable or payable row needs a party, as ERPNext requires; a party is a customer or supplier
	that suits its account."""
	is_party_account = account_type in PARTY_ACCOUNT_TYPES.values()
	if not (row.party_type or row.party):
		if is_party_account:
			frappe.throw(
				_("Row {0}: Party Type and Party is required for Receivable / Payable account {1}").format(
					row.idx, row.account
				)
			)
		return
	if row.party_type not in PARTY_ACCOUNT_TYPES:
		frappe.throw(_("Row {0}: Party Type must be Customer or Supplier.").format(row.idx))
	if not row.party:
		frappe.throw(_("Row {0}: Party is mandatory.").format(row.idx))
	if is_party_account and account_type != PARTY_ACCOUNT_TYPES[row.party_type]:
		frappe.throw(
			_("Row {0}: Account {1} and Party Type {2} have different account types").format(
				row.idx, row.account, _(row.party_type.removeprefix("Books "))
			)
		)


def _set_amounts(row):
	"""Round the amounts to the currency, as the ledger posts them. Books has one currency, so the company
	amounts are the account amounts, as ERPNext's at rate 1."""
	row.debit = row.debit_in_account_currency = rounded(row.debit_in_account_currency)
	row.credit = row.credit_in_account_currency = rounded(row.credit_in_account_currency)


def _debit(row):
	return as_decimal(row.debit_in_account_currency)


def _credit(row):
	return as_decimal(row.credit_in_account_currency)
