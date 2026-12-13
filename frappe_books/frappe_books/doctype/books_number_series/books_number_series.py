# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.naming import NamingSeries

from frappe_books.series import (
	INVALID_SERIES_PREFIX,
	INVALID_SERIES_PREFIX_CHARACTERS,
	series_pattern,
	start_series,
	validate_prefix,
)

SERIES_PREFIX_LENGTH = 100  # Width of the name column of Frappe's tabSeries counter.


class BooksNumberSeries(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		pad_zeros: DF.Int
		reference_type: DF.Literal[
			"",
			"SalesInvoice",
			"SalesQuote",
			"PurchaseInvoice",
			"Payment",
			"JournalEntry",
			"StockMovement",
			"Shipment",
			"PurchaseReceipt",
			"PricingRule",
		]
		start: DF.Int
	# end: auto-generated types

	@property
	def pattern(self) -> str:
		return series_pattern(self.name, self.pad_zeros)

	@property
	def current(self) -> int:
		return NamingSeries(self.pattern).get_current_value()

	def validate(self):
		self.validate_series_name(self.name)

	def before_rename(self, old, new, merge):
		# A merge keeps the series it merges into, which was checked when it was saved.
		if merge:
			self.validate_merge(new)
		else:
			self.validate_series_name(new)

	def validate_merge(self, new):
		"""A merge moves documents and defaults to `new`, so it must number the same documents."""
		if frappe.db.get_value(self.doctype, new, "reference_type") != self.reference_type:
			frappe.throw(_("A Number Series can be merged only into one of the same Reference Type."))

	def validate_series_name(self, name):
		message = _("The following characters cannot be used {0} in a Number Series name.")
		validate_prefix(name, message.format(INVALID_SERIES_PREFIX_CHARACTERS), INVALID_SERIES_PREFIX)
		self.validate_name_length(name)

	def validate_name_length(self, name):
		"""The prefix must fit Frappe's series counter, and the names it gives Frappe's name column."""
		if len(name) > SERIES_PREFIX_LENGTH:
			frappe.throw(
				_("A Number Series prefix cannot be longer than {0} characters.").format(SERIES_PREFIX_LENGTH)
			)
		if len(name) + self.pad_zeros > frappe.db.VARCHAR_LEN:
			frappe.throw(
				_("Prefix and Digits together cannot be longer than {0} characters.").format(
					frappe.db.VARCHAR_LEN
				)
			)

	def after_insert(self):
		start_series(self.pattern, self.start)

	def after_rename(self, old, new, merge):
		start_series(self.pattern, self.start)
