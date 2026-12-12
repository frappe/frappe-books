"""Stock entry, delivery note, and purchase receipt document controllers."""

import frappe
from frappe import _
from frappe.model.document import Document

from frappe_books.accounting.money import as_decimal
from frappe_books.accounting.party import PartyDocumentMixin
from frappe_books.accounting.returns import validate_no_submitted_returns
from frappe_books.company import company_value
from frappe_books.dates import posting_datetime
from frappe_books.frappe_books.doctype.books_item.books_item import company_item_defaults
from frappe_books.inventory import entry_costs, invoice_transfer, stock_posting
from frappe_books.inventory.returns import update_returned_percent, validate_transfer_return
from frappe_books.inventory.serial_numbers import create_series_serial_numbers, fill_serial_numbers
from frappe_books.inventory.stock import (
	create_series_batches,
	populate_stock_rows,
	reverse_transfers,
	start_row_quantities,
	validate_batch_expiry,
	validate_stock_available,
	validate_stock_kept,
	validate_transfer_rows,
)
from frappe_books.permissions import check_preview_permission
from frappe_books.preview import Edits, clear_row_followers
from frappe_books.regional import validate_hsn_codes
from frappe_books.returns import set_quantity_signs, validate_quantity_signs
from frappe_books.series import SeriesNamingMixin
from frappe_books.settings import require_feature, set_default_terms
from frappe_books.status import StatusMixin

# The row warehouse an issue or receipt uses, the default warehouse when empty, and the one it does not use.
PURPOSE_WAREHOUSE_FIELDS = {
	"Material Issue": ("s_warehouse", "t_warehouse"),
	"Material Receipt": ("t_warehouse", "s_warehouse"),
}


def row_follows(stock_qty_field, item_fields, unit_fields=()):
	"""What a stock row takes again from its item and unit, and each quantity from the other."""
	return {
		"item_code": (
			*item_fields,
			"item_name",
			"stock_uom",
			"uom",
			"conversion_factor",
			stock_qty_field,
			"batch_no",
			"serial_no",
		),
		"qty": (stock_qty_field,),
		stock_qty_field: ("qty",),
		"uom": (*unit_fields, "conversion_factor", stock_qty_field),
	}


# A stock entry row's rate is per stock unit, so a new unit leaves it.
ENTRY_ROW_FOLLOWS = row_follows("transfer_qty", ("basic_rate",))
# A delivery note or receipt row's rate is per its unit, so a new unit prices it again.
TRANSFER_ROW_FOLLOWS = row_follows("stock_qty", ("rate", "description", "gst_hsn_code"), ("rate",))


class StockTransactionController(SeriesNamingMixin, Document):
	"""A document that moves stock: checks it is there on submit and cancel, and posts it."""

	def transfer_rows(self) -> list[dict]:
		"""Return each row as the item, stock quantity, rate per stock unit, batch and serial numbers it moves
		between warehouses; the warehouses give the direction, so a return's quantity is positive too."""
		raise NotImplementedError

	def posting_datetime(self):
		"""When the stock moves, which orders its stock ledger entries."""
		return posting_datetime(self.posting_date, self.posting_time)

	def before_submit(self):
		transfers = self.transfer_rows()
		if self.checks_batch_expiry():
			validate_batch_expiry(transfers, self.posting_date)
		validate_stock_available(transfers, self.posting_datetime())

	def checks_batch_expiry(self):
		"""A return takes back stock that left, so an expired batch may come back."""
		return not self.get("return_against")

	def before_cancel(self):
		validate_stock_available(
			reverse_transfers(self.transfer_rows()), self.posting_datetime(), (self.doctype, self.name)
		)

	def on_submit(self):
		stock_posting.post(self)

	def on_cancel(self):
		stock_posting.cancel(self)
		validate_stock_kept(self.transfer_rows(), self.posting_datetime())

	def on_trash(self):
		stock_posting.delete(self)


class StockEntryController(StockTransactionController):
	def before_validate(self):
		self.calculate()

	def checks_batch_expiry(self):
		"""A material issue writes expired stock off, as ERPNext allows it."""
		return self.purpose != "Material Issue"

	def calculate(self):
		"""Fill row warehouses, defaults and the total, without writing anything."""
		set_purpose_warehouses(self)
		start_row_quantities(self.items)
		populate_stock_rows(self.items)
		self.total_amount = entry_costs.total_amount(self.items)

	@frappe.whitelist()
	def preview(self, changed: list[str] | None = None):
		"""Fill what a save would store, without saving, for the form to show it, again after the row edits `changed` names."""
		check_preview_permission(self)
		self.set_number_series()
		clear_row_followers(self, Edits(changed), "items", ENTRY_ROW_FOLLOWS)
		self.calculate()

	def validate(self):
		require_feature("enable_inventory")
		if self.purpose == "Material Receipt":
			create_series_batches(self.items)
			create_series_serial_numbers(self.items)
		transfers = self.transfer_rows()
		_validate_purpose_warehouses(self, transfers)
		validate_transfer_rows(transfers)

	def transfer_rows(self):
		return [
			_transfer_row(row, row.s_warehouse, row.t_warehouse, row.transfer_qty, row.basic_rate)
			for row in self.items
		]


class StockTransferController(StatusMixin, PartyDocumentMixin, StockTransactionController):
	transfer_type = "sales"

	def before_validate(self):
		set_default_terms(self)
		self.is_return = int(bool(self.return_against))
		self.calculate()

	def calculate(self):
		"""Fill row defaults and the grand total, without writing anything."""
		fill_default_warehouse(self.items, "warehouse")
		start_row_quantities(self.items)
		set_quantity_signs(self.items, bool(self.return_against))
		self.grand_total = populate_stock_rows(self.items, *invoice_transfer.source_rows(self))
		if self.transfer_type == "sales" and not self.return_against:
			fill_serial_numbers(self.items)

	def validate(self):
		require_feature("enable_inventory")
		validate_quantity_signs(self)
		if self.transfer_type == "purchase" and not self.return_against:
			create_series_batches(self.items)
			create_series_serial_numbers(self.items)
		validate_transfer_rows(self.transfer_rows())
		validate_hsn_codes(self.items, "gst_hsn_code")
		if self.return_against:
			validate_transfer_return(self)

	def before_cancel(self):
		# Named before the stock check, which would only say the returned stock is short.
		validate_no_submitted_returns(self.doctype, self.name, for_update=True)
		super().before_cancel()

	def before_submit(self):
		# Locks the invoice before the stock check locks the items, as cancelling the invoice does.
		invoice_transfer.validate_transfer(self)
		super().before_submit()
		# Stock moved for an invoice is billed by it, as ERPNext bills a delivery note made from one.
		self.per_billed = 100 if invoice_transfer.source_invoice_name(self) else 0

	def on_submit(self):
		super().on_submit()
		invoice_transfer.update_invoice_balance(self)
		update_returned_percent(self)
		invoice_transfer.update_original_billed_status(self)

	def on_cancel(self):
		super().on_cancel()
		invoice_transfer.update_invoice_balance(self)
		update_returned_percent(self)
		invoice_transfer.update_original_billed_status(self)

	def transfer_rows(self):
		rows = []
		for row in self.items:
			if self.transfer_type == "sales":
				s_warehouse, t_warehouse = row.warehouse, None
			else:
				s_warehouse, t_warehouse = None, row.warehouse
			if self.return_against:
				s_warehouse, t_warehouse = t_warehouse, s_warehouse
			rows.append(
				_transfer_row(
					row, s_warehouse, t_warehouse, abs(as_decimal(row.stock_qty)), row.stock_uom_rate
				)
			)
		return rows

	@frappe.whitelist()
	def preview(self, changed: list[str] | None = None):
		"""Fill what a save would store, without saving, for the form to show it, again after the row edits `changed` names."""
		check_preview_permission(self)
		self.set_number_series()
		clear_row_followers(self, Edits(changed), "items", TRANSFER_ROW_FOLLOWS)
		self.before_validate()


def set_purpose_warehouses(entry):
	"""An issue has no target and a receipt no source; the one they use defaults."""
	used, unused = PURPOSE_WAREHOUSE_FIELDS.get(entry.purpose, (None, None))
	for row in entry.items:
		if unused:
			row.set(unused, None)
	fill_default_warehouse(entry.items, used)


def fill_default_warehouse(rows, fieldname):
	"""Set the item's default warehouse, else the company's, on rows that leave the field empty."""
	empty = [row for row in rows if fieldname and not row.get(fieldname)]
	if not empty:
		return
	warehouse = company_value("default_warehouse")
	defaults = company_item_defaults({row.item_code for row in empty if row.item_code})
	for row in empty:
		row.set(fieldname, defaults.get(row.item_code, {}).get("default_warehouse") or warehouse)


def _transfer_row(row, s_warehouse, t_warehouse, stock_qty, rate):
	return {
		"item_code": row.item_code,
		"s_warehouse": s_warehouse,
		"t_warehouse": t_warehouse,
		"stock_qty": stock_qty,
		"rate": rate,
		"batch_no": row.batch_no,
		"serial_no": row.serial_no,
		"voucher_detail_no": row.name,
	}


def _validate_purpose_warehouses(entry, transfers):
	if entry.purpose == "Repack":
		_validate_repack_warehouses(transfers)
	if entry.purpose == "Material Transfer":
		_validate_transfer_warehouses(transfers)


def _validate_transfer_warehouses(transfers):
	"""Each row moves stock from one warehouse to another, as ERPNext checks."""
	if any(not row["s_warehouse"] or not row["t_warehouse"] for row in transfers):
		frappe.throw(_("Material transfers require both source and target warehouses."))
	for idx, row in enumerate(transfers, start=1):
		if row["s_warehouse"] == row["t_warehouse"]:
			frappe.throw(_("Row #{0}: Source and target warehouse cannot be the same.").format(idx))


def _validate_repack_warehouses(transfers):
	"""Each row either consumes (source only) or produces (target only)."""
	if any(row["s_warehouse"] and row["t_warehouse"] for row in transfers):
		frappe.throw(_("Each Repack row takes either a source or a target warehouse."))
	if not any(row["s_warehouse"] for row in transfers) or not any(row["t_warehouse"] for row in transfers):
		frappe.throw(_("Repack requires both consumed and produced items."))
