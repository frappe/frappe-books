"""Invoice return rules and the original invoice's return status."""

from collections import defaultdict

import frappe
from frappe import _

from frappe_books.accounting.accounts import gst_accounts
from frappe_books.accounting.money import as_decimal, currency_unit
from frappe_books.inventory.invoice_transfer import transferred_rows
from frappe_books.returns import (
	RETURN_LINK_FIELDS,
	charge_key,
	locked_original,
	returned_rows,
	unreturned_charges,
	validate_return_party,
	validate_returned_rows,
)


def sold_rates(return_doc):
	"""Map (item, unit) to the rate the original invoice sold it at, the highest where it sold at several."""
	item_doctype = return_doc.meta.get_field("items").options
	rows = frappe.get_all(
		item_doctype,
		filters={"parent": return_doc.return_against, "parenttype": return_doc.doctype},
		fields=["item_code", "uom", "price_list_rate"],
	)
	rates = {}
	for row in rows:
		key = (row.item_code, row.uom)
		rates[key] = max(rates.get(key, 0), as_decimal(row.price_list_rate))
	return rates


def validate_no_submitted_returns(doctype, name, *, for_update=False):
	"""A document with submitted returns cannot be cancelled before them. A cancel reads them `for_update`, to
	see a return submitted while it waited for the document's lock."""
	names = frappe.db.get_values(
		doctype,
		{"return_against": name, "docstatus": 1},
		"name",
		pluck=True,
		order_by=None,
		for_update=for_update,
	)
	if names:
		frappe.throw(
			_("Cancel the returns of {0} first: {1}.").format(name, ", ".join(names)), frappe.LinkExistsError
		)


def validate_return(invoice):
	original = locked_original(invoice)
	validate_return_party(invoice, original)
	submitting = invoice.docstatus == 1
	returned = returned_rows(original, exclude=invoice.name, for_update=submitting)
	# The serial numbers are the original's, or those the transfers made from it picked.
	validate_returned_rows(original, returned, invoice.items, [*original.items, *transferred_rows(original)])
	_validate_returned_rates(invoice, original)
	_validate_returned_charges(invoice, original)
	_validate_value(invoice, original, len(returned), submitting)


def _validate_returned_charges(invoice, original):
	"""Returns give back at most the Actual charge their original made on each GST account and side."""
	rows = [tax for tax in invoice.taxes if tax.charge_type == "Actual"]
	gst = gst_accounts([tax.account_head for tax in rows])
	if not gst:
		return
	left = unreturned_charges(original, exclude=invoice.name, for_update=True)
	for tax in rows:
		if tax.account_head not in gst or not tax.tax_amount:
			continue
		key = charge_key(tax, given_back=True)
		left[key] -= abs(as_decimal(tax.tax_amount))
		if left[key] < 0:
			frappe.throw(
				_(
					"Row #{0}: Returns against {1} cannot give back more than its Actual charge on {2}."
				).format(tax.idx, original.name, tax.account_head)
			)


def _validate_returned_rates(invoice, original):
	"""A return credits each row at most at the rate, net of discount, its original row sold at, as ERPNext
	checks; a row without a link at most at the item's highest rate."""
	if bool(invoice.discount_after_tax) != bool(original.discount_after_tax):
		frappe.throw(_("A return must discount after tax when its original invoice does, and only then."))
	sold_rows = {row.name: _unit_value(original, row) for row in original.items}
	sold = {}
	for row in original.items:
		sold[row.item_code] = max(sold.get(row.item_code, 0), sold_rows[row.name])
	for row in invoice.items:
		limit = sold_rows.get(row.get(RETURN_LINK_FIELDS[invoice.doctype]), sold.get(row.item_code))
		if limit is None:
			continue
		# A rate is rounded per unit of its row, so another unit can differ by a smallest unit.
		tolerance = currency_unit(invoice.get("currency")) / as_decimal(row.conversion_factor or 1)
		if _unit_value(invoice, row) > limit + tolerance:
			frappe.throw(
				_("Row #{0}: {1} cannot be returned at more than it was sold for in {2}.").format(
					row.idx, row.item_code, original.name
				)
			)


def _unit_value(invoice, row):
	"""What a row charges per stock unit, net of its discount."""
	discount = as_decimal(row.discount_amount) if invoice.discount_after_tax else 0
	return (as_decimal(row.rate) - discount) / as_decimal(row.conversion_factor or 1)


def _validate_value(invoice, original, returned_row_count, for_update):
	returned = _returned_value(original, invoice.name, for_update) + abs(as_decimal(invoice.grand_total))
	billed = abs(as_decimal(original.grand_total))
	# Each returned row is rounded on its own, which can add one smallest unit.
	tolerance = currency_unit(invoice.get("currency")) * (returned_row_count + len(invoice.items))
	if returned > billed + tolerance:
		frappe.throw(_("Returns against {0} cannot exceed its value of {1}.").format(original.name, billed))


def _returned_value(original, exclude, for_update):
	"""What the other submitted returns credit, read like `returned_rows`; a return's total is never above
	zero."""
	totals = frappe.db.get_values(
		original.doctype,
		{"return_against": original.name, "docstatus": 1, "name": ["!=", exclude]},
		"grand_total",
		pluck=True,
		order_by=None,
		for_update=for_update,
	)
	return abs(sum((as_decimal(total) for total in totals), as_decimal(0)))


def update_return_status(return_invoice):
	"""Store whether the submitted returns of the original invoice take back all of each item it billed."""
	original = frappe.get_doc(return_invoice.doctype, return_invoice.return_against)
	is_fully_returned = returns_all(original, returned_rows(original, for_update=True))
	frappe.db.set_value(
		original.doctype, original.name, "is_fully_returned", int(is_fully_returned), update_modified=False
	)


def returns_all(original, rows):
	"""Whether the return `rows` take back all of each item the original billed."""
	returned_quantities = _item_quantities(rows)
	original_quantities = _item_quantities(original.items)
	return bool(original_quantities) and all(
		returned_quantities[item] >= quantity for item, quantity in original_quantities.items()
	)


def _item_quantities(rows):
	quantities = defaultdict(as_decimal)
	for row in rows:
		quantities[row.item_code] += abs(as_decimal(row.stock_qty))
	return quantities
