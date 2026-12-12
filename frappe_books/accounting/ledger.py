"""Balanced general-ledger posting and reversal services."""

from collections import defaultdict
from dataclasses import dataclass

import frappe
from frappe import _
from frappe.utils import getdate

from frappe_books.accounting.money import NUMBER_LIMIT, as_decimal, currency_unit, format_money, rounded
from frappe_books.company import company_value


@dataclass(frozen=True)
class EntryKey:
	account: str
	party: str | None
	party_type: str | None = None


class LedgerPosting:
	def __init__(self, voucher):
		self.voucher = voucher
		self.debits = defaultdict(as_decimal)
		self.credits = defaultdict(as_decimal)

	def debit(self, account, amount, party=None, party_type=None):
		"""Debit the account, for the party if given; its party type is the voucher's unless given."""
		self._add(self.debits, account, amount, party, party_type)

	def credit(self, account, amount, party=None, party_type=None):
		self._add(self.credits, account, amount, party, party_type)

	def is_empty(self):
		"""Whether every entry rounds to zero."""
		return not (_rounded_entries(self.debits) or _rounded_entries(self.credits))

	def post(self):
		debits = _rounded_entries(self.debits)
		credits = _rounded_entries(self.credits)
		_add_round_off(debits, credits, self._entry_count())
		_validate(debits, credits)
		for entries, fieldname in ((debits, "debit"), (credits, "credit")):
			for key, amount in entries.items():
				self._insert_entry(key, fieldname, amount)

	def _insert_entry(self, key, fieldname, amount):
		values = {
			"doctype": "Books GL Entry",
			"posting_date": _posting_date(self.voucher),
			"party_type": key.party_type,
			"party": key.party,
			"account": key.account,
			"debit": 0,
			"credit": 0,
			"voucher_type": self.voucher.doctype,
			"voucher_no": self.voucher.name,
		}
		values[fieldname] = amount
		frappe.get_doc(values).insert(ignore_permissions=True)

	def _entry_count(self):
		"""The entries rounding moves, those that round to zero too."""
		return sum(1 for amount in (*self.debits.values(), *self.credits.values()) if amount)

	def _add(self, entries, account, amount, party, party_type):
		amount = as_decimal(amount)
		if not account:
			frappe.throw(_("A ledger account is required."))
		if amount < 0:
			frappe.throw(_("Ledger amounts cannot be negative."))
		party_type = party and (party_type or self.voucher.party_type)
		entries[EntryKey(account, party, party_type)] += amount


def _rounded_entries(entries):
	rounded_entries = defaultdict(as_decimal)
	for key, amount in entries.items():
		if rounded(amount) != 0:
			rounded_entries[key] = rounded(amount)
	return rounded_entries


def _add_round_off(debits, credits, entry_count):
	"""Absorb the cents lost when each of `entry_count` entries is rounded on its own."""
	difference = _total(debits) - _total(credits)
	if difference == 0:
		return
	if abs(difference) > _round_off_limit(entry_count):
		throw_unbalanced(_total(debits), _total(credits))
	account = company_value("round_off_account")
	if not account:
		frappe.throw(_("Set a round-off account in Books Company."))
	entries = credits if difference > 0 else debits
	entries[EntryKey(account, None)] += abs(difference)


def _round_off_limit(entry_count):
	"""Rounding moves each entry by at most half the smallest currency unit."""
	return currency_unit() * entry_count / 2


def _validate(debits, credits):
	debit = _total(debits)
	credit = _total(credits)
	if debit != credit:
		throw_unbalanced(debit, credit)
	if debit == 0:
		frappe.throw(_("Ledger posting total must be greater than zero."))
	_validate_sizes(debits)
	_validate_sizes(credits)
	validate_leaf_accounts({key.account for key in debits | credits})


def _validate_sizes(entries):
	"""Throw, before the database would, when an entry is too large to store, like the gross amount
	of a discounted row."""
	for key, amount in entries.items():
		if amount >= NUMBER_LIMIT:
			frappe.throw(_("The ledger amount for {0} is too large.").format(key.account))


def _total(entries):
	return sum(entries.values(), as_decimal(0))


def throw_unbalanced(debit, credit):
	frappe.throw(
		_("Total debit {0} must equal total credit {1}.").format(format_money(debit), format_money(credit))
	)


def reverse_entries(voucher):
	"""Reverse the voucher's live entries, read with a locking read: a repost may have replaced them after this
	request's first read."""
	entries = frappe.db.get_values(
		"Books GL Entry",
		{
			"voucher_type": voucher.doctype,
			"voucher_no": voucher.name,
			"is_cancelled": 0,
		},
		["name", "account", "party_type", "party", "debit", "credit"],
		as_dict=True,
		# Reverse newest first, whatever order the list sorts by.
		order_by="creation desc",
		for_update=True,
	)
	for entry in entries:
		frappe.db.set_value("Books GL Entry", entry.name, "is_cancelled", 1, update_modified=False)
		frappe.get_doc(
			{
				"doctype": "Books GL Entry",
				"posting_date": _posting_date(voucher),
				"party_type": entry.party_type,
				"party": entry.party,
				"account": entry.account,
				"debit": entry.credit,
				"credit": entry.debit,
				"voucher_type": voucher.doctype,
				"voucher_no": voucher.name,
				"is_cancelled": 1,
			}
		).insert(ignore_permissions=True)


def delete_entries(voucher):
	frappe.db.delete(
		"Books GL Entry",
		{"voucher_type": voucher.doctype, "voucher_no": voucher.name},
	)


def account_balance(account, date):
	"""Return the account's debit minus credit up to the date, rounded to the currency."""
	rows = frappe.get_all(
		"Books GL Entry",
		filters={"account": account, "posting_date": ["<=", date], "is_cancelled": 0},
		fields=[{"SUB": [{"SUM": "debit"}, {"SUM": "credit"}], "as": "balance"}],
		order_by=None,
	)
	return rounded(rows[0].balance)


def validate_leaf_accounts(accounts):
	"""Refuse missing and group accounts; return each account's group flag and type, by name."""
	rows = frappe.get_all(
		"Books Account",
		filters={"name": ["in", list(accounts)]},
		fields=["name", "is_group", "account_type"],
	)
	account_map = {row.name: row for row in rows}
	for account in accounts:
		if account not in account_map:
			frappe.throw(_("Account {0} does not exist.").format(account))
		if account_map[account].is_group:
			frappe.throw(_("Group account {0} cannot receive a posting.").format(account))
	return account_map


def _posting_date(voucher):
	return getdate(voucher.get("date") or voucher.get("posting_date"))
