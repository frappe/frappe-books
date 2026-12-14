"""Stock movement, shipment, and receipt document controllers."""

import frappe
from frappe import _
from frappe.model.document import Document

from frappe_books.accounting.accounts import validate_item_usage, validate_party_role
from frappe_books.accounting.money import as_decimal
from frappe_books.accounting.returns import (
	RETURN_ROW_FIELD,
	original_rows,
	set_quantity_signs,
	validate_no_submitted_returns,
	validate_quantity_signs,
)
from frappe_books.inventory import entry_costs, invoice_transfer, stock_posting
from frappe_books.inventory.returns import validate_transfer_return
from frappe_books.inventory.stock import (
	create_series_batches,
	create_series_serial_numbers,
	fill_serial_numbers,
	net_rate,
	populate_stock_rows,
	reverse_transfers,
	start_row_quantities,
	validate_batch_expiry,
	validate_item_discounts,
	validate_stock_available,
	validate_stock_kept,
	validate_transfer_rows,
)
from frappe_books.permissions import check_preview_permission
from frappe_books.preview import Edits, clear_row_followers
from frappe_books.regional import validate_hsn_codes
from frappe_books.series import SeriesNamingMixin
from frappe_books.settings import require_feature, require_features, set_default_terms
from frappe_books.status import StatusMixin

# The row location an issue or receipt uses, the default location when empty, and the one it does not use.
MOVEMENT_LOCATION_FIELDS = {
	"MaterialIssue": ("from_location", "to_location"),
	"MaterialReceipt": ("to_location", "from_location"),
}


def row_follows(item_fields=()):
	"""What a stock row takes again from its item and unit, and each quantity from the other.

	A row's rate is per stock unit, so a new unit leaves it.
	"""
	return {
		"item": (
			*item_fields,
			"rate",
			"unit",
			"transfer_unit",
			"unit_conversion_factor",
			"transfer_quantity",
			"batch",
			"serial_number",
		),
		"quantity": ("transfer_quantity",),
		"transfer_quantity": ("quantity",),
		"transfer_unit": ("unit_conversion_factor", "quantity"),
	}


MOVEMENT_ROW_FOLLOWS = row_follows()
# A shipment or receipt row also takes its item's description and HSN code.
TRANSFER_ROW_FOLLOWS = row_follows(("description", "hsn_code"))


class StockTransactionController(StatusMixin, SeriesNamingMixin, Document):
	"""A document that moves stock: checks it is there on submit and cancel, and posts it."""

	def transfer_rows(self) -> list[dict]:
		"""Return each row as the item, quantity, rate, batch and serial numbers it moves between locations;
		the locations give the direction, so a return's quantity is positive too."""
		raise NotImplementedError

	def before_submit(self):
		transfers = self.transfer_rows()
		if self.checks_batch_expiry():
			validate_batch_expiry(transfers, self.date)
		validate_stock_available(transfers, self.date)

	def checks_batch_expiry(self):
		"""A return takes back stock that left, so an expired batch may come back."""
		return not self.get("return_against")

	def before_cancel(self):
		validate_stock_available(
			reverse_transfers(self.transfer_rows()), self.date, (self.doctype, self.name)
		)

	def on_submit(self):
		stock_posting.post(self)

	def on_cancel(self):
		stock_posting.cancel(self)
		validate_stock_kept(self.transfer_rows(), self.date)

	def on_trash(self):
		stock_posting.delete(self)


class StockMovementController(StockTransactionController):
	def before_validate(self):
		self.calculate()

	def checks_batch_expiry(self):
		"""A material issue writes expired stock off, as ERPNext allows it."""
		return self.movement_type != "MaterialIssue"

	def calculate(self):
		"""Fill row locations, defaults and the total, without writing anything."""
		set_movement_locations(self)
		start_row_quantities(self.items)
		populate_stock_rows(self.items)
		self.amount = entry_costs.total_amount(self.items)

	@frappe.whitelist()
	def preview(self, changed: list[str] | None = None):
		"""Fill what a save would store, without saving, for the form to show it, again after the row edits `changed` names."""
		check_preview_permission(self)
		self.set_number_series()
		clear_row_followers(self, Edits(changed), "items", MOVEMENT_ROW_FOLLOWS)
		self.calculate()

	def validate(self):
		require_feature("enable_inventory")
		if self.movement_type == "MaterialReceipt":
			create_series_batches(self.items)
			create_series_serial_numbers(self.items)
		transfers = self.transfer_rows()
		_validate_movement_locations(self, transfers)
		validate_transfer_rows(transfers)

	def transfer_rows(self):
		return [_transfer_row(row, row.from_location, row.to_location, row.quantity) for row in self.items]


class StockTransferController(StockTransactionController):
	transfer_type = "sales"

	def before_validate(self):
		set_default_terms(self)
		self.calculate()

	def calculate(self):
		"""Fill row defaults and the grand total, without writing anything."""
		fill_default_location(self.items, "location")
		start_row_quantities(self.items)
		set_quantity_signs(self.items, bool(self.return_against))
		self.grand_total = populate_stock_rows(
			self.items, *original_rows(self), rated_items=_rated_items(self)
		)
		if self.transfer_type == "sales" and not self.return_against:
			fill_serial_numbers(self.items)

	def validate(self):
		require_feature("enable_inventory")
		require_features(self, {"return_against": "enable_invoice_returns"})
		validate_quantity_signs(self)
		validate_party_role(self, self.transfer_type == "purchase")
		validate_item_usage(self, self.transfer_type == "purchase")
		if self.transfer_type == "purchase" and not self.return_against:
			create_series_batches(self.items)
			create_series_serial_numbers(self.items)
		validate_item_discounts(self.items)
		validate_transfer_rows(self.transfer_rows())
		validate_hsn_codes(self.items)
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

	def on_submit(self):
		super().on_submit()
		invoice_transfer.update_invoice_balance(self)
		self.update_returned_status()
		invoice_transfer.update_original_billed_status(self)

	def on_cancel(self):
		super().on_cancel()
		invoice_transfer.update_invoice_balance(self)
		self.update_returned_status()
		invoice_transfer.update_original_billed_status(self)

	def transfer_rows(self):
		rows = []
		for row in self.items:
			if self.transfer_type == "sales":
				from_location, to_location = row.location, None
			else:
				from_location, to_location = None, row.location
			if self.return_against:
				from_location, to_location = to_location, from_location
			rows.append(_transfer_row(row, from_location, to_location, abs(as_decimal(row.quantity))))
		return rows

	@frappe.whitelist()
	def preview(self, changed: list[str] | None = None):
		"""Fill what a save would store, without saving, for the form to show it, again after the row edits `changed` names."""
		check_preview_permission(self)
		self.set_number_series()
		clear_row_followers(self, Edits(changed), "items", TRANSFER_ROW_FOLLOWS)
		self.before_validate()

	def update_returned_status(self):
		"""Flag the original transfer as returned while a submitted return against it remains."""
		if not self.return_against:
			return
		# A locking read sees a return of the same original committed after this request's first read.
		is_returned = frappe.db.get_values(
			self.doctype,
			{"return_against": self.return_against, "docstatus": 1},
			"name",
			limit=1,
			order_by=None,
			for_update=True,
		)
		frappe.db.set_value(
			self.doctype, self.return_against, "is_returned", int(bool(is_returned)), update_modified=False
		)


def set_movement_locations(movement):
	"""An issue has no destination and a receipt no source; the one they use defaults."""
	used, unused = MOVEMENT_LOCATION_FIELDS.get(movement.movement_type, (None, None))
	for row in movement.items:
		if unused:
			row.set(unused, None)
	fill_default_location(movement.items, used)


def fill_default_location(rows, fieldname):
	"""Set the Inventory Settings default location on rows that leave the field empty."""
	location = fieldname and frappe.db.get_single_value("Books Inventory Settings", "default_location")
	for row in rows:
		if location and not row.get(fieldname):
			row.set(fieldname, location)


def _rated_items(transfer) -> set:
	"""The items whose rows keep their rate, even a zero one: an invoice's, and those of a return's rows that
	take their original row's rate."""
	returned = {row.item for row in transfer.items if row.get(RETURN_ROW_FIELD)}
	return invoice_transfer.invoice_items(transfer) | returned


def _transfer_row(row, from_location, to_location, quantity):
	return {
		"item": row.item,
		"from_location": from_location,
		"to_location": to_location,
		"quantity": quantity,
		"rate": net_rate(row),
		"batch": row.batch,
		"serial_number": row.serial_number,
		"reference_row": row.name,
	}


def _validate_movement_locations(movement, transfers):
	if movement.movement_type == "Manufacture":
		_validate_manufacture_locations(transfers)
	if movement.movement_type == "MaterialTransfer":
		_validate_transfer_locations(transfers)


def _validate_transfer_locations(transfers):
	"""Each row moves stock from one location to another, as ERPNext checks."""
	if any(not row["from_location"] or not row["to_location"] for row in transfers):
		frappe.throw(_("Material transfers require both source and destination locations."))
	for idx, row in enumerate(transfers, start=1):
		if row["from_location"] == row["to_location"]:
			frappe.throw(_("Row #{0}: Source and destination location cannot be the same.").format(idx))


def _validate_manufacture_locations(transfers):
	"""Each row either consumes (source only) or produces (destination only)."""
	if any(row["from_location"] and row["to_location"] for row in transfers):
		frappe.throw(_("Only From or To can be set for Manufacture"))
	if not any(row["from_location"] for row in transfers) or not any(row["to_location"] for row in transfers):
		frappe.throw(_("Manufacture requires both consumed and produced items."))
