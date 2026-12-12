# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.mapper import get_mapped_doc

from frappe_books.accounting.invoice import InvoiceController
from frappe_books.accounting.money import company_currency
from frappe_books.frappe_books.doctype.books_lead.books_lead import make_customer


class BooksQuotation(InvoiceController):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from frappe_books.frappe_books.doctype.books_item_wise_tax_detail.books_item_wise_tax_detail import (
			BooksItemWiseTaxDetail,
		)
		from frappe_books.frappe_books.doctype.books_pricing_rule_detail.books_pricing_rule_detail import (
			BooksPricingRuleDetail,
		)
		from frappe_books.frappe_books.doctype.books_quotation_item.books_quotation_item import (
			BooksQuotationItem,
		)
		from frappe_books.frappe_books.doctype.books_sales_taxes_and_charges.books_sales_taxes_and_charges import (
			BooksSalesTaxesandCharges,
		)

		amended_from: DF.Link | None
		base_grand_total: DF.Currency
		company: DF.Link | None
		conversion_rate: DF.Float
		currency: DF.Link | None
		discount_after_tax: DF.Check
		discount_after_tax_amount: DF.Currency
		grand_total: DF.Currency
		item_wise_tax_details: DF.Table[BooksItemWiseTaxDetail]
		items: DF.Table[BooksQuotationItem]
		naming_series: DF.Link
		net_total: DF.Currency
		party_name: DF.DynamicLink
		pricing_rules: DF.Table[BooksPricingRuleDetail]
		quotation_to: DF.Link
		selling_price_list: DF.Link | None
		status: DF.Literal["Draft", "Open", "Cancelled"]
		taxes: DF.Table[BooksSalesTaxesandCharges]
		taxes_and_charges: DF.Link | None
		terms: DF.TextEditor | None
		total_taxes_and_charges: DF.Currency
		transaction_date: DF.Date
	# end: auto-generated types

	transaction_type = "quote"
	is_purchase = False
	party_field = "party_name"
	party_account_type = None
	party_account_field = None
	item_account_field = None
	date_field = "transaction_date"

	def populate_party_defaults(self):
		"""Check the party type before its defaults are read from it."""
		if self.quotation_to not in ("Books Customer", "Books Lead"):
			frappe.throw(_("A quotation goes to a customer or a lead."))
		return super().populate_party_defaults()

	@property
	def party_type(self):
		return self.quotation_to

	def on_submit(self):
		self.update_lead()

	def on_cancel(self):
		self.update_lead()

	def update_lead(self):
		if self.quotation_to == "Books Lead":
			frappe.get_doc("Books Lead", self.party_name).update_status()


@frappe.whitelist(methods=["POST"])
def make_sales_invoice(source_name: str):
	return get_mapped_doc(
		"Books Quotation",
		source_name,
		{
			"Books Quotation": {
				"doctype": "Books Sales Invoice",
				"validation": {"docstatus": ["=", 1]},
				"field_no_map": ["naming_series"],
			},
			"Books Quotation Item": {"doctype": "Books Sales Invoice Item"},
			"Books Sales Taxes and Charges": {"doctype": "Books Sales Taxes and Charges"},
		},
		postprocess=_set_invoice,
	)


def _set_invoice(quote, invoice):
	invoice.customer = _customer_of(quote)
	frappe.has_permission("Books Customer", "read", invoice.customer, throw=True)
	_validate_customer_currency(quote, invoice.customer)
	invoice.fill_mapped_values()


def _validate_customer_currency(quote, customer):
	"""Refuse a customer who bills in another currency, as quoted charges and discounts would not convert."""
	currency = frappe.db.get_value("Books Customer", customer, "default_currency") or company_currency()
	if currency != quote.currency:
		frappe.throw(
			_("Customer {0} bills in {1}, but quotation {2} is in {3}. Make a new quotation in {1}.").format(
				customer, currency, quote.name, quote.currency
			)
		)


def _customer_of(quote):
	"""The quote's customer. A lead's quote goes to the lead's customer, made first if missing, as in ERPNext."""
	if quote.quotation_to == "Books Customer":
		return quote.party_name
	customer = frappe.db.get_value("Books Customer", {"lead_name": quote.party_name})
	return customer or _make_lead_customer(quote.party_name)


def _make_lead_customer(lead):
	"""Make the lead's customer, unless a customer of its name is not the lead's."""
	customer = make_customer(lead)
	if frappe.db.exists("Books Customer", customer.name):
		frappe.throw(
			_(
				"Customer {0} already exists and is not linked to lead {1}. Rename the lead or that customer, then try again."
			).format(customer.name, lead)
		)
	return customer.insert().name
