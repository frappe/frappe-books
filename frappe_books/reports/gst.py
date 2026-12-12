from collections import defaultdict
from datetime import date

import frappe
from frappe import _
from frappe.model.base_document import get_controller
from frappe.utils import add_months, create_batch, getdate

from frappe_books.accounting.money import as_decimal, currency_unit, rounded, sum_decimal
from frappe_books.accounting.party_contacts import party_field
from frappe_books.regional import INDIAN_STATES, gst_state
from frappe_books.reports.filters import datetime_conditions

# The amount field of each GST head an account holds.
TAX_AMOUNT_FIELDS = {"IGST": "igst_amount", "CGST": "cgst_amount", "SGST": "sgst_amount"}
IN_STATE_HEADS = ("CGST", "SGST")
# GSTR-1's place of supply, code 96, for a party abroad.
OTHER_COUNTRIES = "Other Countries"
# CGST rule 59(4): interstate B2C invoices above this value are listed one by one. Notification
# 12/2024-Central Tax lowered it from 2,50,000 to 1,00,000 from 1 August 2024.
LARGE_B2C_INVOICE = 100000
LARGE_B2C_INVOICE_FROM = date(2024, 8, 1)
LARGE_B2C_INVOICE_BEFORE = 250000
CREDIT_NOTES = ("CDNR", "CDNUR")
# SQLite allows 32766 query parameters.
IN_LIST_BATCH_SIZE = 1000


def get_default_filters() -> dict:
	today = getdate()
	return {"from_date": add_months(today, -3), "to_date": today, "transfer_type": "B2B"}


def get_columns(filters) -> list[dict]:
	transfer_type = filters.get("transfer_type") or "B2B"
	note = transfer_type in CREDIT_NOTES
	columns = [
		{"fieldname": "party", "label": _("Party"), "fieldtype": "Data", "width": 180},
		{
			"fieldname": "invoice_no",
			"label": _("Note No.") if note else _("Invoice No."),
			"fieldtype": "Data",
		},
		{
			"fieldname": "invoice_value",
			"label": _("Note Value") if note else _("Invoice Value"),
			"fieldtype": "Currency",
		},
		{
			"fieldname": "invoice_date",
			"label": _("Note Date") if note else _("Invoice Date"),
			"fieldtype": "Date",
		},
		{"fieldname": "place", "label": _("Place of supply"), "fieldtype": "Data"},
		{"fieldname": "rate", "label": _("Rate"), "fieldtype": "Data", "width": 60},
		{"fieldname": "taxable_value", "label": _("Taxable Value"), "fieldtype": "Currency"},
		{"fieldname": "reverse_charge", "label": _("Reverse Chrg."), "fieldtype": "Data"},
		{"fieldname": "igst_amount", "label": _("Integrated Tax"), "fieldtype": "Currency"},
		{"fieldname": "cgst_amount", "label": _("Central Tax"), "fieldtype": "Currency"},
		{"fieldname": "sgst_amount", "label": _("State Tax"), "fieldtype": "Currency"},
	]
	if transfer_type in ("B2B", "CDNR"):
		columns.insert(0, {"fieldname": "gstin", "label": _("GSTIN No."), "fieldtype": "Data", "width": 180})
	return columns


def get_data(doctype, filters) -> list[dict]:
	"""Return one row per submitted invoice and tax rate, in the company currency."""
	invoices = _invoices(doctype, filters)
	if not invoices:
		return []
	names = [invoice.name for invoice in invoices]
	items = _items(doctype, names)
	taxes = _gst_taxes(doctype, names)
	details = _tax_details(doctype, names, taxes)
	posted = _posted_taxes(invoices, taxes)
	party_type = get_controller(doctype).party_type
	places = _party_places(party_type, {invoice.party for invoice in invoices})
	company_state = _company_state()
	originals = _originals(
		doctype, {invoice.return_against for invoice in invoices if invoice.return_against}
	)
	items_by_invoice = defaultdict(list)
	for item in items:
		items_by_invoice[item.parent].append(item)
	rows = []
	for invoice in invoices:
		gstin, place = places[invoice.party]
		header = _row_header(invoice, gstin, place, company_state, originals.get(invoice.return_against))
		rows += _invoice_rows(invoice, items_by_invoice[invoice.name], details, posted, header, company_state)
	transfer_type = _purchase_transfer_type if doctype == "Books Purchase Invoice" else _transfer_type
	return [row for row in rows if _matches(row, filters, transfer_type)]


def place_of_supply(invoice) -> str:
	"""The place of supply the GSTR reports give a sales invoice, for its print."""
	_gstin, place = _party_places("Books Customer", {invoice.customer}).get(invoice.customer, ("", ""))
	accounts = [tax.account_head for tax in invoice.taxes]
	heads = frappe.get_all("Books Account", filters={"name": ["in", accounts]}, pluck="gst_head")
	return _supply_place(place, heads, _company_state())


def _company_state():
	return _gstin_state(frappe.db.get_single_value("Books Accounting Settings", "gstin"))


def _invoices(doctype, filters):
	conditions = [
		["docstatus", "=", 1],
		*datetime_conditions("posting_date", filters.get("from_date"), filters.get("to_date")),
	]
	return frappe.get_list(
		doctype,
		filters=conditions,
		fields=[
			"name",
			f"{get_controller(doctype).party_field} as party",
			"posting_date",
			"base_grand_total",
			"conversion_rate",
			"return_against",
		],
		order_by="posting_date asc, posting_time asc, name asc",
	)


def _originals(doctype, names):
	"""Return the invoices that the credit notes return, by name."""
	invoices = _get_list_in(doctype, "name", names, fields=["name", "posting_date", "base_grand_total"])
	return {invoice.name: invoice for invoice in invoices}


def _items(doctype, names):
	return _child_rows(doctype, "items", names, ["parent", "name", "amount"], order_by="idx asc")


def _gst_taxes(doctype, names):
	"""The invoices' tax rows on accounts with a GST head."""
	fields = ["name", "parent", "tax_amount", "account_head", "account_head.gst_head as gst_head"]
	return [row for row in _child_rows(doctype, "taxes", names, fields) if row.gst_head]


def _tax_details(doctype, names, taxes):
	"""Map each item row to its GST taxes: their account, head, rate and amount in the company currency."""
	taxes = {row.name: row for row in taxes}
	details = defaultdict(list)
	for detail in _child_rows(
		doctype, "item_wise_tax_details", names, ["item_row", "tax_row", "rate", "amount", "taxable_amount"]
	):
		if tax := taxes.get(detail.tax_row):
			details[detail.item_row].append(
				frappe._dict(detail, gst_head=tax.gst_head, account_head=tax.account_head)
			)
	return details


def _posted_taxes(invoices, taxes):
	"""Each invoice's tax on each GST account, as the ledger posts it.

	The ledger converts the tax rows of each account and side together, then rounds them.
	"""
	rates = {invoice.name: as_decimal(invoice.conversion_rate or 1) for invoice in invoices}
	entries = defaultdict(as_decimal)
	for row in taxes:
		amount = as_decimal(row.tax_amount)
		entries[row.parent, row.account_head, amount > 0] += amount * rates[row.parent]
	posted = defaultdict(as_decimal)
	for (invoice, account, _side), amount in entries.items():
		posted[invoice, account] += rounded(amount)
	return posted


def _child_rows(doctype, fieldname, names, fields, **kwargs):
	return _get_list_in(
		frappe.get_meta(doctype).get_field(fieldname).options,
		"parent",
		names,
		filters={"parenttype": doctype, "parentfield": fieldname},
		fields=fields,
		parent_doctype=doctype,
		**kwargs,
	)


def _party_places(party_type, parties):
	"""Return each customer's or supplier's GSTIN and place of supply."""
	address_field = party_field(party_type, "primary_address")
	rows = _get_list_in(party_type, "name", parties, fields=["name", "gstin", f"{address_field} as address"])
	addresses = {row.address for row in rows if row.address}
	fields = ["name", "state", "country"]
	places = {
		row.name: _address_place(row) for row in _get_list_in("Address", "name", addresses, fields=fields)
	}
	return {row.name: (row.gstin or "", _place(row, places)) for row in rows}


def _get_list_in(doctype, fieldname, values, filters=None, **kwargs):
	"""`frappe.get_list` of rows whose `fieldname` is in `values`, queried in batches."""
	rows = []
	for batch in create_batch(list(values), IN_LIST_BATCH_SIZE):
		rows += frappe.get_list(doctype, filters={**(filters or {}), fieldname: ["in", batch]}, **kwargs)
	return rows


def _address_place(address):
	"""The GST state of an Indian address; an address abroad is in other countries."""
	if address.country and address.country != "India":
		return OTHER_COUNTRIES
	return gst_state(address)


def _place(party, places):
	"""The place of the party's address, or else the state of its GSTIN."""
	return places.get(party.address) or _gstin_state(party.gstin)


def _gstin_state(gstin):
	return INDIAN_STATES.get((gstin or "")[:2], "")


def _row_header(invoice, gstin, place, company_state, original):
	return {
		"gstin": gstin,
		"party": invoice.party,
		"invoice_no": invoice.name,
		"invoice_date": getdate(invoice.posting_date),
		# Reverse charge depends on what is supplied, not on the GSTIN, and Books records no such supply.
		"reverse_charge": "N",
		"in_state": bool(company_state) and company_state == place,
		"place": place,
		"invoice_value": as_decimal(invoice.base_grand_total),
		"return_against": invoice.return_against,
		# A credit note is B2C-Large when the invoice it returns is.
		"above_b2c_limit": _is_above_b2c_limit(original or invoice),
	}


def _is_above_b2c_limit(invoice):
	date = getdate(invoice.posting_date)
	limit = LARGE_B2C_INVOICE if date >= LARGE_B2C_INVOICE_FROM else LARGE_B2C_INVOICE_BEFORE
	return as_decimal(invoice.base_grand_total) > limit


def _invoice_rows(invoice, items, details, posted, header, company_state):
	"""One row per tax rate: its rows' amounts, and their share of the posted taxes."""
	rows = {}
	# The item-wise tax of each rate on each GST account, which weighs its share of the account's tax.
	weights = defaultdict(lambda: defaultdict(as_decimal))
	for item in items:
		item_details = details[item.name]
		rate = sum_decimal(detail.rate for detail in item_details)
		row = rows.setdefault(rate, {**header, "rate": rate, "taxable_value": as_decimal(0)})
		row["taxable_value"] += as_decimal(item.amount)
		for detail in item_details:
			if field := _add_head(row, detail.gst_head):
				weights[detail.account_head, field][rate] += _unrounded_tax(detail)
	_set_posted_taxes(invoice, rows, weights, posted)
	for row in rows.values():
		row["taxable_value"] = rounded(row["taxable_value"] * as_decimal(invoice.conversion_rate or 1))
		_set_in_state_place(row, company_state)
	return list(rows.values())


def _set_posted_taxes(invoice, rows, weights, posted):
	"""Share each GST account's tax as the ledger posts it among the rates it taxes, by their item-wise tax."""
	for (account, field), rate_weights in weights.items():
		shares = _shares(posted[invoice.name, account], list(rate_weights.values()))
		for rate, share in zip(rate_weights, shares, strict=True):
			rows[rate][field] += share


def _shares(total, weights):
	"""Split `total` by `weights` in whole units by largest remainder, every share in the sign of `total`.

	Weights against the sign of their sum get nothing; weights that sum to zero split it equally.
	"""
	weights = _aligned(weights)
	units = int(abs(total) / currency_unit())
	exact = [units * weight / sum_decimal(weights) for weight in weights]
	counts = [int(value) for value in exact]
	by_remainder = sorted(range(len(exact)), key=lambda index: (counts[index] - exact[index], index))
	for index in by_remainder[: units - sum(counts)]:
		counts[index] += 1
	sign = -1 if total < 0 else 1
	return [sign * count * currency_unit() for count in counts]


def _aligned(weights):
	"""Weights in the sign of their sum, the rest zero; all ones when they sum to zero."""
	weight_total = sum_decimal(weights)
	if not weight_total:
		return [as_decimal(1) for _weight in weights]
	return [max(as_decimal(weight) / weight_total, as_decimal(0)) for weight in weights]


def _set_in_state_place(row, company_state):
	heads = [head for head, field in TAX_AMOUNT_FIELDS.items() if field in row]
	place = _supply_place(row["place"], heads, company_state)
	if place != row["place"]:
		row.update(place=place, in_state=True)


def _supply_place(place, heads, company_state):
	"""The party's place; a party with no known state is in the company's state when charged CGST or SGST."""
	if place or not set(heads) & set(IN_STATE_HEADS):
		return place
	return company_state


def _add_head(row, head):
	"""Show a GST head's tax on the row, from zero, and return its field."""
	field = TAX_AMOUNT_FIELDS.get(head)
	if not field:
		return None
	row.setdefault(field, as_decimal(0))
	if head == "IGST":
		row["in_state"] = False
	return field


def _unrounded_tax(detail):
	"""The item's tax in the company currency. The details round it per item; an actual charge has no rate."""
	if not detail.rate:
		return as_decimal(detail.amount)
	return as_decimal(detail.taxable_amount) * as_decimal(detail.rate) / 100


def _transfer_type(row):
	"""Return the one GSTR section a row belongs to."""
	if row["place"] == OTHER_COUNTRIES:
		return "CDNUR" if row["return_against"] else "EXP"
	if row["rate"] == 0:
		return "NR"
	if row["gstin"]:
		return "CDNR" if row["return_against"] else "B2B"
	if not row["in_state"] and row["above_b2c_limit"]:
		return "CDNUR" if row["return_against"] else "B2CL"
	# Credit notes of other consumer invoices reduce B2C-Small, as GSTR-1 table 7 nets them.
	return "B2CS"


def _purchase_transfer_type(row):
	"""GSTR-2 lists every purchase from an unregistered supplier as B2BUR, and its notes as CDNUR."""
	transfer_type = _transfer_type(row)
	if transfer_type in ("B2B", "CDNR", "NR"):
		return transfer_type
	return "CDNUR" if row["return_against"] else "B2BUR"


def _matches(row, filters, transfer_type):
	place = filters.get("place")
	if place and INDIAN_STATES.get(place) != row["place"]:
		return False
	return not filters.get("transfer_type") or transfer_type(row) == filters.get("transfer_type")
