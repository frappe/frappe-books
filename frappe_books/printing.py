"""Jinja methods the Books print formats use: settings, totals and Books formatting."""

from __future__ import annotations

from collections import defaultdict
from decimal import ROUND_HALF_UP
from typing import Any
from urllib.parse import quote

import frappe
from babel import Locale
from babel.numbers import parse_pattern
from frappe import _
from frappe.contacts.doctype.address.address import render_address
from frappe.custom.doctype.property_setter.property_setter import delete_property_setter, make_property_setter
from frappe.model import no_value_fields, table_fields
from frappe.model.meta import get_field_precision
from frappe.permissions import validate_desk_user
from frappe.utils import flt, formatdate, money_in_words
from frappe.www.printview import get_font, get_print_style, get_rendered_template
from jinja2 import TemplateError

from frappe_books.accounting import settlement
from frappe_books.accounting.invoice import (
	InvoiceController,
	PostingInvoiceController,
)
from frappe_books.accounting.money import as_decimal, company_currency, sum_decimal
from frappe_books.accounting.payment import PaymentController, netted_references, tax_share
from frappe_books.company import company_value
from frappe_books.inventory.transaction import StockEntryController, StockTransferController
from frappe_books.permissions import BOOKS_MODULE
from frappe_books.settings import is_public_image

# The tax IDs print formats show, by the doctype that holds each.
TAX_ID_FIELDS = {"gstin": "Books Accounting Settings", "tax_id": "Books Company"}
# The DocTypes Books prints, by the virtual Books Defaults field that shows each one's default print format.
PRINT_FORMAT_FIELDS = {
	"quotation_print_template": "Books Quotation",
	"sales_invoice_print_template": "Books Sales Invoice",
	"purchase_invoice_print_template": "Books Purchase Invoice",
	"journal_entry_print_template": "Books Journal Entry",
	"payment_print_template": "Books Payment Entry",
	"delivery_note_print_template": "Books Delivery Note",
	"purchase_receipt_print_template": "Books Purchase Receipt",
	"stock_entry_print_template": "Books Stock Entry",
}


def get_print_settings() -> dict[str, Any]:
	"""Books Print Settings with the company address and tax IDs, and Frappe's print font, for print formats."""
	settings = frappe.get_cached_doc("Books Print Settings")
	address = render_address(settings.address, check_permissions=False)
	return {
		**settings.as_dict(no_default_fields=True),
		# A logo saved before Books checked it can be unsafe in a format copied before the upgrade,
		# and those formats print it unescaped, so it is percent-encoded too.
		"logo": quote(settings.logo, safe="/") if is_public_image(settings.logo) else None,
		"address": address,
		"gstin": frappe.db.get_single_value("Books Accounting Settings", "gstin"),
		"tax_id": company_value("tax_id"),
		# The font-family Frappe prints in, for templates that set their own
		"font": get_font(frappe.get_cached_doc("Print Settings")),
	}


def books_format(value, fieldtype: str, currency: str | None = None) -> str:
	"""Format a value as the Books app does, by the Books System Settings."""
	if value is None or value == "":
		return ""
	settings = frappe.get_cached_doc("Books System Settings")
	if fieldtype == "Currency":
		return format_amount(value, currency or company_currency(), settings)
	if fieldtype == "Float":
		return format_float(value, settings)
	if fieldtype == "Date":
		return formatdate(value, settings.date_format)
	return str(value)


def format_amount(value, currency: str, settings) -> str:
	"""The currency symbol, then the number to the display precision."""
	number = format_number(value, settings.currency_precision, settings)
	symbol = frappe.db.get_value("Currency", currency, "symbol", cache=True)
	return f"{symbol} {number}" if symbol else number


def format_float(value, settings) -> str:
	"""Desk's read-only Float: Frappe's float precision, no decimals for a whole number."""
	precision = 0 if flt(value) % 1 == 0 else get_field_precision(frappe._dict(fieldtype="Float"))
	return format_number(value, precision, settings)


def format_number(value, precision: int, settings) -> str:
	"""The number to `precision` decimals, grouped by the Books locale."""
	locale = Locale.parse(settings.locale, sep="-")
	pattern = parse_pattern(locale.decimal_formats[None])
	pattern.frac_prec = (precision, precision)
	# The Books app rounds half away from zero, where babel rounds half to even.
	return pattern.apply(as_decimal(value).quantize(as_decimal(10) ** -precision, ROUND_HALF_UP), locale)


def get_print_totals(doc) -> dict[str, Any]:
	"""Return the totals a print format shows besides the document's own fields."""
	if isinstance(doc, InvoiceController):
		return _invoice_totals(doc)
	if isinstance(doc, PaymentController):
		return _payment_totals(doc)
	if isinstance(doc, StockTransferController):
		return _amount_totals(doc.grand_total, company_currency())
	if isinstance(doc, StockEntryController):
		return _amount_totals(doc.total_amount, company_currency())
	return {}


def _amount_totals(amount, currency) -> dict[str, Any]:
	return {"sub_total": amount, "grand_total_in_words": amount_in_words(amount, currency)}


def _invoice_totals(invoice) -> dict[str, Any]:
	"""Also the rows' total before their discounts, and the discounts, which the rows' amounts are net of."""
	totals = _amount_totals(invoice.grand_total, invoice.currency)
	totals["sub_total"] = as_decimal(invoice.grand_total) - as_decimal(invoice.total_taxes_and_charges)
	totals["gross_total"] = invoice.gross_total
	totals["discount"] = invoice.total_discount
	if isinstance(invoice, PostingInvoiceController):
		totals["payment_details"] = _payment_details(invoice)
	return totals


def _payment_details(invoice) -> list[dict[str, Any]]:
	"""Each submitted payment the user can read, with its allocation to the invoice and the balance after it.

	The balances count back from the invoice's outstanding amount, so the last one always matches it.
	"""
	allocations = frappe.get_list(
		"Books Payment Entry Reference",
		filters={"reference_doctype": invoice.doctype, "reference_name": invoice.name, "docstatus": 1},
		fields=["parent", "allocated_amount"],
		parent_doctype="Books Payment Entry",
	)
	allocated = defaultdict(as_decimal)
	for row in allocations:
		# A payment that nets the invoice off allocates it a negative amount; it settles it all the same.
		allocated[row.parent] += abs(as_decimal(row.allocated_amount))
	payments = frappe.get_list(
		"Books Payment Entry",
		filters={"name": ["in", list(allocated)]},
		fields=["name", "mode_of_payment", "paid_amount"],
		order_by="posting_date asc, name asc",
	)
	balance = settlement.due(invoice) + sum_decimal(allocated[payment.name] for payment in payments)
	details = []
	for payment in payments:
		balance -= allocated[payment.name]
		details.append(
			{
				"allocated_amount": allocated[payment.name],
				"paid_amount": payment.paid_amount,
				"mode_of_payment": payment.mode_of_payment,
				"outstanding_amount": balance,
			}
		)
	return details


def _payment_totals(payment) -> dict[str, Any]:
	taxes = _payment_taxes(payment)
	currency = company_currency()
	settled = payment.party_amount
	totals = _amount_totals(settled, currency)
	totals["settled_amount"] = settled
	totals["sub_total"] = settled - sum_decimal(tax["amount"] for tax in taxes)
	totals["paid_amount_in_words"] = amount_in_words(payment.paid_amount, currency)
	totals["taxes"] = taxes
	return totals


def _payment_taxes(payment) -> list[dict[str, Any]]:
	"""Each tax of the paid invoices: what the payment realised of an invoice's tax, else the share it settles."""
	realised = defaultdict(as_decimal)
	netted = netted_references(payment)
	for row in payment.realised_taxes:
		# A realised tax counts against the payment for an invoice it nets off.
		sign = -1 if (row.reference_doctype, row.reference_name) in netted else 1
		realised[row.reference_doctype, row.reference_name, row.from_account] += sign * as_decimal(row.amount)
	taxes = _invoice_taxes(payment.references)
	shares = defaultdict(as_decimal)
	for row in payment.references:
		for tax in taxes[row.reference_doctype, row.reference_name]:
			key = (row.reference_doctype, row.reference_name, tax.account_head)
			# Each row carries its invoice's totals.
			shares[key] += tax_share(tax, tax, as_decimal(row.allocated_amount))
	amounts = defaultdict(as_decimal)
	for key, share in shares.items():
		amounts[key[2]] += realised.get(key, share)
	return [{"account": account, "amount": amount} for account, amount in amounts.items()]


def _invoice_taxes(references) -> dict[tuple[str, str], list]:
	"""The tax rows of the referenced invoices with their invoice's totals, by invoice."""
	names = defaultdict(set)
	for row in references:
		names[row.reference_doctype].add(row.reference_name)
	taxes = defaultdict(list)
	for doctype, invoice_names in names.items():
		for tax in _taxes_with_totals(doctype, invoice_names):
			taxes[doctype, tax.name].append(tax)
	return taxes


def _taxes_with_totals(doctype, names):
	invoice = frappe.qb.DocType(doctype)
	tax = frappe.qb.DocType(frappe.get_meta(doctype).get_field("taxes").options)
	return (
		frappe.qb.from_(invoice)
		.join(tax)
		.on((tax.parent == invoice.name) & (tax.parenttype == doctype))
		.select(
			invoice.name,
			invoice.base_grand_total,
			invoice.conversion_rate,
			invoice.return_against,
			tax.account_head,
			tax.tax_amount,
		)
		.where(invoice.name.isin(list(names)) & (invoice.base_grand_total != 0))
		.orderby(tax.idx)
		.run(as_dict=True)
	)


def tax_label(tax) -> str:
	"""A tax row's account with its rate, as "CGST 9%", when the row has one."""
	return f"{tax.account_head} {flt(tax.rate):g}%" if flt(tax.rate) else tax.account_head


def amount_in_words(amount, currency) -> str:
	return money_in_words(abs(flt(amount)), currency)


def default_print_format(doctype: str) -> str | None:
	return frappe.get_meta(doctype).default_print_format or None


def set_default_print_format(doctype: str, print_format: str | None) -> None:
	"""Set or clear a DocType's default print format, as Frappe's Set as Default does."""
	if print_format:
		make_property_setter(doctype, None, "default_print_format", print_format, "Data", for_doctype=True)
	else:
		delete_property_setter(doctype, "default_print_format")


def update_default_print_formats(print_formats: dict[str, str | None]) -> None:
	"""Set the default print formats that change, by DocType."""
	for doctype, print_format in print_formats.items():
		if (print_format or None) != default_print_format(doctype):
			validate_print_format(print_format, doctype)
			set_default_print_format(doctype, print_format)


def validate_print_format(print_format: str | None, doctype: str) -> None:
	if print_format and frappe.db.get_value("Print Format", print_format, "doc_type") != doctype:
		frappe.throw(_("{0} is not a print format for {1}.").format(print_format, _(doctype)))


@frappe.whitelist(methods=["POST"])
def preview_print_format(doctype: str, name: str, html: str, css: str | None = None) -> dict[str, str]:
	"""Render unsaved print format HTML for a document, as Frappe's print preview does."""
	frappe.has_permission("Print Format", "write", throw=True)
	print_format = frappe.get_doc(
		{
			"doctype": "Print Format",
			"name": "Books Print Preview",
			"doc_type": doctype,
			"custom_format": 1,
			"html": html,
			"css": css,
		}
	)
	try:
		body = get_rendered_template(frappe.get_doc(doctype, name), print_format=print_format)
	except TemplateError as error:
		frappe.throw(template_error_message(error), title=_("Template Error"))
	return {"html": body, "style": get_print_style(print_format=print_format)}


def template_error_message(error: TemplateError) -> str:
	line = getattr(error, "lineno", None)
	return _("Line {0}: {1}").format(line, error.message) if line else str(error)


@frappe.whitelist()
def get_print_hints(doctype: str) -> dict[str, Any]:
	"""The values a print format for `doctype` can show, with their labels."""
	validate_desk_user()
	if not has_print_templates(doctype):
		frappe.throw(_("There are no print templates for {0}.").format(_(doctype)))
	frappe.has_permission(doctype, "read", throw=True)
	return {
		"doc": {"name": _("Name"), **field_hints(frappe.get_meta(doctype))},
		"print": {
			**field_hints(frappe.get_meta("Books Print Settings")),
			**{
				fieldname: _(frappe.get_meta(doctype).get_label(fieldname))
				for fieldname, doctype in TAX_ID_FIELDS.items()
			},
		},
	}


def has_print_templates(doctype: str) -> bool:
	"""A DocType Books prints, or a Books DocType someone made a print format for."""
	return doctype in PRINT_FORMAT_FIELDS.values() or bool(
		frappe.db.get_value("DocType", doctype, "module") == BOOKS_MODULE
		and frappe.db.exists("Print Format", {"doc_type": doctype})
	)


def field_hints(meta) -> dict[str, Any]:
	"""Field labels by fieldname, with a child table as a list of its row's labels."""
	hints = {}
	for field in meta.fields:
		if field.fieldtype in table_fields:
			hints[field.fieldname] = [field_hints(frappe.get_meta(field.options))]
		elif field.fieldtype not in no_value_fields:
			hints[field.fieldname] = _(field.label)
	return hints
