# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document

from frappe_books.permissions import check_preview_permission
from frappe_books.settings import require_feature


class BooksItemEnquiry(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		contact: DF.Data | None
		customer: DF.Data | None
		description: DF.Text | None
		item: DF.Data
		name: DF.Int | None
		similar_product: DF.Data | None
	# end: auto-generated types

	_DOCTYPE_NAME = "Books Item Enquiry"

	def before_validate(self):
		self.set_contact()

	def validate(self):
		require_feature("enable_point_of_sale")
		require_feature("enable_item_enquiry")

	@frappe.whitelist()
	def preview(self):
		"""Fill the contact a save would, without saving, for the form to show it."""
		check_preview_permission(self)
		self.set_contact()

	def set_contact(self):
		"""An enquiry without a contact takes its customer's phone number, which the user can read."""
		if (
			self.customer
			and not self.contact
			and frappe.db.exists("Books Party", self.customer)
			and frappe.has_permission("Books Party", "read", self.customer)
		):
			self.contact = frappe.db.get_value("Books Party", self.customer, "phone")
