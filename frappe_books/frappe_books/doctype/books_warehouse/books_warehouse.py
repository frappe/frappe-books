# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class BooksWarehouse(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		address: DF.Link | None
		company: DF.Link | None
		is_group: DF.Check
		warehouse_name: DF.Data
	# end: auto-generated types

	_DOCTYPE_NAME = "Books Warehouse"

	def validate(self):
		self.validate_group_conversion()

	def validate_group_conversion(self):
		"""A warehouse with stock transactions cannot become a group, as ERPNext refuses it."""
		if self.is_new() or not self.is_group or not self.has_value_changed("is_group"):
			return
		if frappe.db.exists("Books Stock Ledger Entry", {"warehouse": self.name}):
			frappe.throw(
				_("Warehouse {0} has stock transactions and cannot be made a group.").format(self.name)
			)
