# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from collections import defaultdict

import barcodenumber
import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc
from frappe.utils import flt, getdate

from frappe_books.accounting.accounts import latest_ledger_account, validate_row_accounts
from frappe_books.company import company_value, default_company
from frappe_books.permissions import check_preview_permission, reset_new_rows_above_permlevel
from frappe_books.regional import validate_hsn_codes
from frappe_books.series import INVALID_PREFIX_CHARACTERS, ITEM_SERIES, item_series_pattern, validate_pattern


class BooksItem(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from frappe_books.frappe_books.doctype.books_item_barcode.books_item_barcode import BooksItemBarcode
		from frappe_books.frappe_books.doctype.books_item_default.books_item_default import BooksItemDefault
		from frappe_books.frappe_books.doctype.books_item_tax.books_item_tax import BooksItemTax
		from frappe_books.frappe_books.doctype.books_uom_conversion_detail.books_uom_conversion_detail import (
			BooksUOMConversionDetail,
		)

		barcodes: DF.Table[BooksItemBarcode]
		batch_number_series: DF.Data | None
		create_new_batch: DF.Check
		description: DF.Text | None
		gst_hsn_code: DF.Data | None
		has_batch_no: DF.Check
		has_serial_no: DF.Check
		image: DF.AttachImage | None
		is_stock_item: DF.Check
		item_code: DF.Data
		item_defaults: DF.Table[BooksItemDefault]
		item_group: DF.Link | None
		item_name: DF.Data | None
		item_type: DF.Literal["Product", "Service"]
		serial_no_series: DF.Data | None
		standard_rate: DF.Currency
		stock_uom: DF.Link | None
		taxes: DF.Table[BooksItemTax]
		uoms: DF.Table[BooksUOMConversionDetail]
	# end: auto-generated types

	_DOCTYPE_NAME = "Books Item"

	def before_insert(self):
		# The accounts of a new item's defaults are the server's to fill for users who cannot write them.
		reset_new_rows_above_permlevel(self)

	def before_validate(self):
		# Named by its code, an item is titled by it too unless it has a name of its own.
		self.item_name = self.item_name or self.item_code
		for flag, fieldname in ITEM_SERIES.values():
			if self.get(flag):
				self.set(fieldname, item_series_pattern(self.get(fieldname)))
		# A batch series makes the batches its receipts need, as ERPNext's switch says.
		self.create_new_batch = int(bool(self.has_batch_no and self.batch_number_series))
		self.sort_taxes()
		self.set_missing_values()

	def sort_taxes(self):
		"""The newest Valid From first, as the form lists them; a row without a date goes last."""
		# ISO dates sort as text; an empty one sorts last.
		self.taxes.sort(key=lambda row: str(row.valid_from or ""), reverse=True)
		for idx, row in enumerate(self.taxes, start=1):
			row.idx = idx

	def set_missing_values(self):
		"""The one company's row takes the chart's accounts for what it leaves empty."""
		company = default_company()
		for row in self.item_defaults:
			row.company = row.company or company
		row = self.get("item_defaults", {"company": company})
		row = row[0] if row else self.append("item_defaults", {"company": company})
		row.income_account = row.income_account or _default_income_account(self.item_type)
		row.expense_account = row.expense_account or _default_expense_account(self.is_stock_item)

	@frappe.whitelist()
	def preview(self):
		"""Fill the values a save would fill, without saving, for the form to show them."""
		check_preview_permission(self)
		# Frappe fills fetched values, like the item group's HSN code, while it checks the links.
		self.get_invalid_links()
		self.set_missing_values()

	def validate(self):
		self.validate_stock_settings()
		self.validate_accounts()
		validate_hsn_codes([self], "gst_hsn_code")
		self.validate_unit_conversions()
		self.validate_series()
		self.validate_barcodes()
		self.validate_barcode_types()

	def validate_stock_settings(self):
		if self.is_stock_item and self.item_type != "Product":
			frappe.throw(_("Only products can track inventory."))
		if self.has_serial_no and not self.is_stock_item:
			frappe.throw(_("Only items that track inventory can have serial numbers."))
		if self.has_batch_no and not self.is_stock_item:
			frappe.throw(_("Only items that track inventory can have batches."))

	def validate_unit_conversions(self):
		units = [row.uom for row in self.uoms]
		if len(units) != len(set(units)):
			frappe.throw(_("Each unit can have only one conversion factor."))
		if any(flt(row.conversion_factor) <= 0 for row in self.uoms):
			frappe.throw(_("Conversion factors must be greater than zero."))
		for row in self.uoms:
			# Invoices take 1 for the stock unit, as in ERPNext.
			if row.uom == self.stock_uom and flt(row.conversion_factor) != 1:
				frappe.throw(
					_("Conversion factor for default Unit of Measure must be 1 in row {0}").format(row.idx)
				)

	def validate_series(self):
		for flag, fieldname in ITEM_SERIES.values():
			if self.get(flag) and self.get(fieldname):
				message = _("{0} cannot contain the following characters: {1}")
				label = _(self.meta.get_label(fieldname))
				validate_pattern(self.get(fieldname), message.format(label, INVALID_PREFIX_CHARACTERS))

	def validate_barcodes(self):
		"""A barcode names one item, as in ERPNext; checked before the database's unique index refuses it."""
		barcodes = [row.barcode for row in self.barcodes if row.barcode]
		if not barcodes:
			return
		if len(barcodes) != len(set(barcodes)):
			frappe.throw(_("Each barcode can be used only once."), frappe.UniqueValidationError)
		used = frappe.get_all(
			"Books Item Barcode",
			filters={"barcode": ["in", barcodes], "parent": ["!=", self.name]},
			fields=["barcode", "parent"],
			limit=1,
		)
		if used:
			frappe.throw(
				_("Barcode {0} already used in Item {1}").format(used[0].barcode, used[0].parent),
				frappe.UniqueValidationError,
			)

	def validate_barcode_types(self):
		"""A barcode is a valid code of its type, as ERPNext checks; a type `barcodenumber` does not know is not checked."""
		for row in self.barcodes:
			if not (row.barcode and row.barcode_type):
				continue
			barcode_type = barcodenumber_type(row.barcode_type, row.barcode)
			if barcode_type in barcodenumber.barcodes() and not barcodenumber.check_code(
				barcode_type, row.barcode
			):
				frappe.throw(_("Barcode {0} is not a valid {1} code").format(row.barcode, row.barcode_type))

	def validate_accounts(self):
		"""One row per company, with accounts of the kinds its invoices post to."""
		companies = [row.company for row in self.item_defaults]
		if len(companies) != len(set(companies)):
			frappe.throw(_("Cannot set multiple Item Defaults for a company."))
		for fieldname in ("income_account", "expense_account"):
			root_types = item_account_root_types(fieldname, self.is_stock_item)
			validate_row_accounts(self.item_defaults, fieldname, root_types=root_types)


def barcodenumber_type(barcode_type, barcode):
	"""`barcodenumber`'s name for a barcode type, as ERPNext maps it: an EAN by its length."""
	name = barcode_type.replace("-", "").upper()
	if name == "EAN":
		return {8: "EAN8", 13: "EAN13"}.get(len(barcode), name)
	return {"UPCA": "UPC"}.get(name, name)


def item_account_root_types(fieldname, is_stock_item):
	"""Items sell into income; a tracked item is bought into stock received but not billed, a liability."""
	if fieldname == "income_account":
		return ("Income",)
	return ("Liability",) if is_stock_item else ("Expense",)


def _default_income_account(item_type):
	"""Services sell into the chart's Service ledger when it has one, else items into the company's
	default income account."""
	if item_type == "Service" and frappe.db.exists("Books Account", {"name": "Service", "is_group": 0}):
		return "Service"
	return company_value("default_income_account")


def _default_expense_account(is_stock_item):
	"""Tracked items are bought into stock received but not billed, others into cost of goods sold."""
	if is_stock_item:
		return company_value("stock_received_but_not_billed")
	return latest_ledger_account("Cost of Goods Sold")


def company_item_defaults(names):
	"""Map each named item to its Books Item Default row for the one company."""
	if not names:
		return {}
	rows = frappe.get_all(
		"Books Item Default",
		filters={"parenttype": "Books Item", "parent": ["in", sorted(names)], "company": default_company()},
		fields=["parent", "income_account", "expense_account", "default_warehouse"],
	)
	return {row.parent: row for row in rows}


def item_tax_templates(items, date):
	"""Map each item to the tax template its taxes, else its group's, apply on `date`, as ERPNext picks it."""
	parents = {item.name for item in items} | {item.item_group for item in items if item.item_group}
	taxes = defaultdict(list)
	for row in frappe.get_all(
		"Books Item Tax",
		filters={"parenttype": ["in", ["Books Item", "Books Item Group"]], "parent": ["in", sorted(parents)]},
		fields=["parenttype", "parent", "item_tax_template", "valid_from"],
	):
		taxes[row.parenttype, row.parent].append(row)
	return {
		item.name: _applicable_template(taxes["Books Item", item.name], date)
		or _applicable_template(taxes["Books Item Group", item.item_group], date)
		for item in items
	}


def _applicable_template(taxes, date):
	"""The template of the latest row valid on `date`; a row without a date always applies."""
	date = getdate(date)
	for row in sorted(taxes, key=lambda row: row.valid_from or date.min, reverse=True):
		if not row.valid_from or row.valid_from <= date:
			return row.item_tax_template
	return None


@frappe.whitelist()
def make_sales_invoice(source_name: str):
	return _map_invoice(source_name, "Books Sales Invoice")


@frappe.whitelist()
def make_purchase_invoice(source_name: str):
	return _map_invoice(source_name, "Books Purchase Invoice")


def _map_invoice(item, invoice_doctype):
	"""Return an unsaved invoice for one of the item, priced as a save would price it."""
	return get_mapped_doc(
		"Books Item", item, {"Books Item": {"doctype": invoice_doctype}}, postprocess=_bill_item
	)


def _bill_item(item, invoice):
	invoice.append("items", {"item_code": item.name, "qty": 1})
	invoice.fill_mapped_values()
