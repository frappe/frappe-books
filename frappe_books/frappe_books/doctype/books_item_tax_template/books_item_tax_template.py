# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from frappe_books.accounting.accounts import validate_tax_accounts
from frappe_books.accounting.ledger import validate_leaf_accounts


class BooksItemTaxTemplate(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from frappe_books.frappe_books.doctype.books_item_tax_template_detail.books_item_tax_template_detail import (
			BooksItemTaxTemplateDetail,
		)

		company: DF.Link | None
		taxes: DF.Table[BooksItemTaxTemplateDetail]
		title: DF.Data
	# end: auto-generated types

	_DOCTYPE_NAME = "Books Item Tax Template"

	def validate(self):
		self.validate_unique_tax_types()
		# Invoices post to these accounts.
		validate_tax_accounts(self.taxes, "tax_type")
		validate_leaf_accounts({row.payment_account for row in self.taxes} - {None, ""})

	def validate_unique_tax_types(self):
		# Invoices read one rate per account.
		seen = set()
		for row in self.taxes:
			if row.tax_type in seen:
				frappe.throw(_("{0} entered twice in Item Tax").format(row.tax_type))
			seen.add(row.tax_type)
