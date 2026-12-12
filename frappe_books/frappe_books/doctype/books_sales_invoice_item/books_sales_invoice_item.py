# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

from frappe_books.accounting.invoice import gross_amount as row_gross_amount


class BooksSalesInvoiceItem(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		amount: DF.Currency
		batch_no: DF.Link | None
		conversion_factor: DF.Float
		delivered_qty: DF.Float
		delivery_note: DF.Link | None
		description: DF.TextEditor | None
		discount_amount: DF.Currency
		discount_percentage: DF.Percent
		dn_detail: DF.Data | None
		gross_amount: DF.Currency
		gst_hsn_code: DF.Data | None
		income_account: DF.Link
		is_free_item: DF.Check
		is_manual_rate: DF.Check
		item_code: DF.Link
		item_name: DF.Data
		item_tax_template: DF.Link | None
		net_amount: DF.Currency
		net_rate: DF.Currency
		parent: DF.Data
		parentfield: DF.Data
		parenttype: DF.Data
		price_list_rate: DF.Currency
		pricing_rules: DF.SmallText | None
		qty: DF.Float
		rate: DF.Currency
		sales_invoice_item: DF.Data | None
		serial_no: DF.Text | None
		stock_qty: DF.Float
		stock_uom: DF.Link | None
		stock_uom_rate: DF.Currency
		uom: DF.Link | None
	# end: auto-generated types

	_DOCTYPE_NAME = "Books Sales Invoice Item"

	@property
	def gross_amount(self):
		"""The row's amount before its discount."""
		return row_gross_amount(self.parent_doc, self) if self.parent_doc else self.amount


def on_doctype_update():
	# Posting and cancelling lock the submitted rows of a link, which this index finds alone.
	frappe.db.add_index("Books Sales Invoice Item", ["delivery_note", "docstatus"])
