# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.mapper import get_mapped_doc

from frappe_books.accounting.invoice import InvoiceController
from frappe_books.accounting.money import company_currency
from frappe_books.frappe_books.doctype.books_lead.books_lead import make_customer
from frappe_books.inventory.availability import validate_sale_batch_stock


class BooksSalesQuote(InvoiceController):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from frappe_books.frappe_books.doctype.books_pricing_rule_detail.books_pricing_rule_detail import (
			BooksPricingRuleDetail,
		)
		from frappe_books.frappe_books.doctype.books_sales_quote_item.books_sales_quote_item import (
			BooksSalesQuoteItem,
		)
		from frappe_books.frappe_books.doctype.books_tax_summary.books_tax_summary import (
			BooksTaxSummary,
		)

		amended_from: DF.Link | None
		attachment: DF.Attach | None
		base_grand_total: DF.Currency
		currency: DF.Link | None
		date: DF.Datetime
		discount_after_tax: DF.Check
		exchange_rate: DF.Float
		grand_total: DF.Currency
		is_fully_returned: DF.Check
		items: DF.Table[BooksSalesQuoteItem]
		net_total: DF.Currency
		number_series: DF.Link
		outstanding_amount: DF.Currency
		party: DF.DynamicLink
		price_list: DF.Link | None
		pricing_rule_detail: DF.Table[BooksPricingRuleDetail]
		reference_type: DF.Link
		status: DF.Literal["Saved", "Submitted", "Cancelled"]
		taxes: DF.Table[BooksTaxSummary]
		terms: DF.Text | None
		total_discount: DF.Currency
	# end: auto-generated types

	transaction_type = "quote"
	is_purchase = False
	party_account_type = None
	item_account_field = "income_account"

	def validate(self):
		super().validate()
		validate_sale_batch_stock(self)

	def on_submit(self):
		self.update_lead()

	def on_cancel(self):
		self.update_lead()

	def update_lead(self):
		if self.reference_type == "Books Lead":
			frappe.get_doc("Books Lead", self.party).update_status()


@frappe.whitelist(methods=["POST"])
def make_sales_invoice(source_name: str):
	return get_mapped_doc(
		"Books Sales Quote",
		source_name,
		{
			"Books Sales Quote": {
				"doctype": "Books Sales Invoice",
				"validation": {"docstatus": ["=", 1]},
				"field_no_map": ["date", "number_series", "attachment"],
			},
			"Books Sales Quote Item": {"doctype": "Books Sales Invoice Item"},
		},
		postprocess=_set_invoice_details,
	)


def _set_invoice_details(quote, invoice):
	invoice.party = _customer_of(quote)
	frappe.has_permission("Books Party", "read", invoice.party, throw=True)
	_validate_customer_currency(quote, invoice.party)
	invoice.account = frappe.db.get_value("Books Party", invoice.party, "default_account")
	invoice.fill_mapped_values()


def _validate_customer_currency(quote, customer):
	"""Refuse a customer who bills in another currency, as quoted charges and discounts would not convert."""
	currency = frappe.db.get_value("Books Party", customer, "currency") or company_currency()
	if currency != quote.currency:
		frappe.throw(
			_("Customer {0} bills in {1}, but quotation {2} is in {3}. Make a new quotation in {1}.").format(
				customer, currency, quote.name, quote.currency
			)
		)


def _customer_of(quote):
	"""The quote's customer. A lead's quote goes to the lead's customer, made first if missing, as in ERPNext."""
	if quote.reference_type == "Books Party":
		return quote.party
	customer = frappe.db.get_value("Books Party", {"from_lead": quote.party})
	return customer or _make_lead_customer(quote.party)


def _make_lead_customer(lead):
	"""Make the lead's customer, unless a party of its name is not the lead's."""
	# Frappe v16's mapper does not enforce the mapper's HTTP method, so a GET must not insert.
	if frappe.request and frappe.request.method != "POST":
		frappe.throw_permission_error()
	customer = make_customer(lead)
	if frappe.db.exists("Books Party", customer.name):
		frappe.throw(
			_(
				"Customer {0} already exists and is not linked to lead {1}. Rename the lead or that customer, then try again."
			).format(customer.name, lead)
		)
	return customer.insert().name
