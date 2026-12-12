from itertools import count

import frappe
from frappe import _

from frappe_books.accounting.money import as_decimal, sum_decimal
from frappe_books.reports.financial_statements import PROFIT_AND_LOSS
from frappe_books.reports.periods import get_fiscal_year

DOCTYPE = "Books GL Entry"
BALANCE = {"SUB": [{"SUM": "debit"}, {"SUM": "credit"}], "as": "balance"}
GROUP_FIELDS = ("party", "account", "voucher_no")
# Groups that carry a balance from before the period; a document has none.
OPENING_GROUP_FIELDS = ("party", "account")
ENTRY_FIELDS = [
	"account",
	"posting_date",
	"debit",
	"credit",
	"voucher_type",
	"voucher_no",
	"party_type",
	"party",
	"is_cancelled",
]


def get_columns(filters) -> list[dict]:
	columns = [
		{"fieldname": "index", "label": "#", "fieldtype": "Int", "width": 60},
		{
			"fieldname": "account",
			"label": _("Account"),
			"fieldtype": "Link",
			"options": "Books Account",
			"width": 180,
		},
		{"fieldname": "date", "label": _("Date"), "fieldtype": "Date"},
		{"fieldname": "debit", "label": _("Debit"), "fieldtype": "Currency", "width": 150},
		{"fieldname": "credit", "label": _("Credit"), "fieldtype": "Currency", "width": 150},
		{"fieldname": "balance", "label": _("Balance"), "fieldtype": "Currency", "width": 150},
		{
			"fieldname": "party_type",
			"label": _("Party Type"),
			"fieldtype": "Link",
			"options": "DocType",
			"hidden": 1,
		},
		{"fieldname": "party", "label": _("Party"), "fieldtype": "Dynamic Link", "options": "party_type"},
		{"fieldname": "voucher_no", "label": _("Ref Name"), "fieldtype": "Data"},
		{"fieldname": "voucher_type", "label": _("Ref Type"), "fieldtype": "Data"},
	]
	if filters.get("is_cancelled"):
		columns.append({"fieldname": "is_cancelled", "label": _("Cancelled"), "fieldtype": "Check"})
	return columns


def get_data(filters) -> list[dict]:
	"""Return a period's ledger rows with opening, running, group and closing balances."""
	conditions = _conditions(filters)
	group_field = filters.get("group_by") if filters.get("group_by") in GROUP_FIELDS else None
	opening_field = group_field if group_field in OPENING_GROUP_FIELDS else None
	openings = _opening_balances(conditions, filters, opening_field)
	groups = _grouped_entries(_period_entries(conditions, filters), openings, group_field)
	index = count(1)
	rows = []
	for key, entries in groups.items():
		rows += _group_rows(key, entries, openings.get(key, as_decimal(0)), filters, index)
	if not rows or rows[-1]:
		rows.append({})
	rows.append(_closing_row(groups, openings))
	return rows


def _conditions(filters):
	conditions = [
		[fieldname, "=", filters[fieldname]]
		for fieldname in ("voucher_no", "party")
		if filters.get(fieldname)
	]
	# A type of All filters nothing.
	conditions += [
		[fieldname, "=", filters[fieldname]]
		for fieldname in ("voucher_type", "party_type")
		if filters.get(fieldname) not in (None, "", "All")
	]
	if filters.get("account"):
		# A group account shows the entries of the accounts under it.
		conditions.append(["account", "descendants of (inclusive)", filters["account"]])
	if not filters.get("is_cancelled"):
		conditions.append(["is_cancelled", "=", 0])
	return conditions


def _shows_opening(filters):
	"""A period shows its opening balance, but a document has none to show."""
	return bool(filters.get("from_date")) and filters.get("group_by") != "voucher_no"


def _opening_balances(conditions, filters, group_field):
	if not _shows_opening(filters):
		return {}
	rows = frappe.get_list(
		DOCTYPE,
		filters=[*conditions, ["posting_date", "<", filters["from_date"]]],
		or_filters=_carried_forward(filters, group_field),
		fields=[group_field, BALANCE] if group_field else [BALANCE],
		group_by=group_field,
		order_by=group_field,
	)
	return {(row.get(group_field) if group_field else "") or "": as_decimal(row.balance) for row in rows}


def _carried_forward(filters, group_field):
	"""An account's or party's income and expense carry forward only from the fiscal year start.

	ERPNext opens only such ledgers; the opening of the whole ledger keeps every year, so it balances.
	"""
	if not (filters.get("account") or filters.get("party") or group_field):
		return None
	year_start = get_fiscal_year(filters["from_date"])[0]
	return [["account.root_type", "not in", PROFIT_AND_LOSS], ["posting_date", ">=", year_start]]


def _period_entries(conditions, filters):
	dates = [["posting_date", ">=", filters.get("from_date")], ["posting_date", "<=", filters.get("to_date")]]
	direction = "asc" if filters.get("ascending") else "desc"
	return frappe.get_list(
		DOCTYPE,
		filters=[*conditions, *(date for date in dates if date[2])],
		fields=ENTRY_FIELDS,
		order_by=f"posting_date {direction}, creation {direction}",
	)


def _grouped_entries(entries, openings, group_field):
	if not group_field:
		return {"": entries}
	groups = {}
	for entry in entries:
		groups.setdefault(entry.get(group_field) or "", []).append(entry)
	if group_field in OPENING_GROUP_FIELDS:
		for key in openings:
			groups.setdefault(key, [])
	return groups


def _group_rows(key, entries, opening, filters, index):
	rows = [_entry_row(entry, next(index)) for entry in entries]
	# Balances run in posting order even when the newest entries show first.
	balance = opening
	for row in rows if filters.get("ascending") else reversed(rows):
		balance += row["debit"] - row["credit"]
		row["balance"] = balance
	if _shows_opening(filters):
		rows.insert(0, _opening_row(key, opening, filters.get("group_by")))
	if filters.get("group_by") in GROUP_FIELDS:
		rows += [_total_row(rows, balance), {}]
	return rows


def _entry_row(entry, index):
	return {
		"type": "entry",
		"index": index,
		"account": entry.account,
		"date": entry.posting_date,
		"debit": as_decimal(entry.debit),
		"credit": as_decimal(entry.credit),
		"party_type": entry.party_type,
		"party": entry.party,
		"voucher_type": entry.voucher_type,
		"voucher_no": entry.voucher_no,
		"is_cancelled": bool(entry.is_cancelled),
	}


def _opening_row(key, opening, group_by):
	row = {"type": "opening", "debit": as_decimal(0), "credit": as_decimal(0), "balance": opening}
	if group_by in GROUP_FIELDS:
		row[group_by] = key
	row["account"] = _("Opening: {0}").format(_(key)) if group_by == "account" else _("Opening")
	return row


def _total_row(rows, balance):
	entries = [row for row in rows if row["type"] == "entry"]
	return {
		"type": "total",
		"account": _("Total"),
		"debit": sum_decimal(row["debit"] for row in entries),
		"credit": sum_decimal(row["credit"] for row in entries),
		"balance": balance,
	}


def _closing_row(groups, openings):
	entries = [entry for group in groups.values() for entry in group]
	debit = sum_decimal(entry.debit for entry in entries)
	credit = sum_decimal(entry.credit for entry in entries)
	return {
		"type": "closing",
		"account": _("Closing"),
		"debit": debit,
		"credit": credit,
		"balance": sum_decimal(openings.values()) + debit - credit,
	}
