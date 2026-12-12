# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import json

import frappe
from frappe.tests import IntegrationTestCase

from frappe_books.accounting.accounts import PAYMENT_ACCOUNT_TYPES
from frappe_books.frappe_books.doctype.books_defaults.books_defaults import ACCOUNT_TYPES, PRINT_FORMAT_FIELDS


class IntegrationTestBooksDefaults(IntegrationTestCase):
	def test_pickers_offer_what_the_settings_accept(self):
		link_filters = {
			df.fieldname: json.loads(df.link_filters)
			for df in frappe.get_meta("Books Defaults").fields
			if df.link_filters
		}

		print_formats = {**PRINT_FORMAT_FIELDS, "pos_print_template": "Books Sales Invoice"}
		for fieldname, doctype in print_formats.items():
			self.assertEqual(link_filters[fieldname], [["Print Format", "doc_type", "=", doctype]])
		account = [
			["Books Account", "is_group", "=", 0],
			["Books Account", "account_type", "in", list(PAYMENT_ACCOUNT_TYPES)],
		]
		for fieldname in ACCOUNT_TYPES:
			self.assertEqual(link_filters[fieldname], account)

	def test_cash_denominations_are_above_zero_and_listed_once(self):
		for denominations, message in (
			([10, 0], "at least the smallest currency unit"),
			([10, -5], "at least the smallest currency unit"),
			([0.004], "at least the smallest currency unit"),
			([0.25, 0.25], "listed only once"),
			([0.011, 0.014], "listed only once"),
		):
			with self.subTest(denominations=denominations):
				defaults = frappe.get_single("Books Defaults")
				defaults.set("pos_cash_denominations", [{"denomination": value} for value in denominations])
				self.assertRaisesRegex(frappe.ValidationError, message, defaults.save)

	def test_cash_denominations_are_saved_in_cash_units(self):
		defaults = frappe.get_single("Books Defaults")
		defaults.set("pos_cash_denominations", [{"denomination": 0.011}])
		defaults.save()
		self.assertEqual(float(defaults.pos_cash_denominations[0].denomination), 0.01)
