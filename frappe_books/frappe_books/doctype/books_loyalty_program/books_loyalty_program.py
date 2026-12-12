# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.utils import getdate

from frappe_books.accounting.accounts import validate_account
from frappe_books.accounting.money import as_decimal
from frappe_books.commerce.loyalty import program_status, program_uses
from frappe_books.settings import require_feature


class BooksLoyaltyProgram(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from frappe_books.frappe_books.doctype.books_loyalty_program_collection.books_loyalty_program_collection import (
			BooksLoyaltyProgramCollection,
		)

		collection_rules: DF.Table[BooksLoyaltyProgramCollection]
		company: DF.Link | None
		conversion_factor: DF.Float
		expense_account: DF.Link
		expiry_duration: DF.Int
		from_date: DF.Date
		is_enabled: DF.Check
		loyalty_program_name: DF.Data
		maximum_use: DF.Int
		status: DF.Literal["Active", "Disabled", "Expired", "Maxed"]
		to_date: DF.Date
		used: DF.Int
	# end: auto-generated types

	_DOCTYPE_NAME = "Books Loyalty Program"

	def validate(self):
		require_feature("enable_loyalty_point_program")
		if getdate(self.from_date) > getdate(self.to_date):
			frappe.throw(_("Loyalty program start date must be on or before its end date."))
		self.used = 0 if self.is_new() else program_uses(self.name)
		# The messages /books shows at these fields.
		if self.maximum_use < 0:
			frappe.throw(_("Maximum use cannot be negative"))
		if self.maximum_use and self.used > self.maximum_use:
			frappe.throw(_("Used count cannot exceed maximum use limit"))
		if as_decimal(self.conversion_factor) < 0:
			frappe.throw(_("Loyalty conversion factor cannot be negative."))
		self.validate_tiers()
		# Redeemed points post here.
		validate_account(self, "expense_account", root_types=("Expense",))
		self.status = program_status(self)

	def validate_tiers(self):
		minimums = _minimums(self)
		if len(minimums) != len(set(minimums)):
			frappe.throw(_("Each loyalty tier must have a unique minimum spend."))
		for row in self.collection_rules:
			if as_decimal(row.collection_factor) < 0 or as_decimal(row.min_spent) < 0:
				frappe.throw(_("Loyalty tier values cannot be negative."))
		# As ERPNext: every customer in the program is in a tier from their first sale. A program saved
		# before this rule keeps its tiers until they change, so it can still be disabled.
		before = self.get_doc_before_save()
		if minimums and minimums[0] != 0 and (not before or _minimums(before) != minimums):
			frappe.throw(_("The lowest loyalty tier must have a minimum spend of 0."))


def _minimums(program):
	return sorted(as_decimal(row.min_spent) for row in program.collection_rules)
