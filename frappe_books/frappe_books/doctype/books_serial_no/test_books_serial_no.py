# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, now_datetime

from frappe_books.frappe_books.doctype.books_delivery_note.test_books_delivery_note import seed_stock
from frappe_books.frappe_books.doctype.books_stock_entry.test_books_stock_entry import movement_values
from frappe_books.tests.accounting import (
	make_account,
	make_item,
	make_warehouse,
	posting_values,
	unique_name,
)


class IntegrationTestBooksSerialNo(IntegrationTestCase):
	def setUp(self):
		self.item = make_serial_item()
		self.serial_number = unique_name("SER")
		seed_stock(self.item, quantity=1, rate=10, serial_number=self.serial_number)

	def test_save_keeps_the_status_stock_postings_set(self):
		serial = frappe.get_doc("Books Serial No", self.serial_number)
		serial.status = "Delivered"
		serial.save()

		self.assertEqual(frappe.db.get_value("Books Serial No", serial.name, "status"), "Active")

	def test_new_serial_number_is_inactive_until_stock_arrives(self):
		serial = frappe.get_doc(
			{
				"doctype": "Books Serial No",
				"serial_no": unique_name("SER"),
				"item_code": self.item,
				"status": "Delivered",
			}
		).insert()

		self.assertEqual(serial.status, "Inactive")

	def test_a_back_dated_receipt_cannot_take_in_a_serial_number_that_moves_later(self):
		row = {"item_code": self.item, "qty": 1, "basic_rate": 10, "serial_no": self.serial_number}
		issue = movement_values("Material Issue", [{**row, "s_warehouse": "Stores"}])
		frappe.get_doc({**issue, **posting_values(add_days(now_datetime(), 1))}).insert().submit()
		receipt = movement_values("Material Receipt", [{**row, "t_warehouse": "Stores"}])
		receipt = frappe.get_doc({**receipt, **posting_values(add_days(now_datetime(), -1))}).insert()

		self.assertRaisesRegex(frappe.ValidationError, "has later transactions", receipt.submit)

	def test_an_issue_cannot_be_cancelled_once_its_serial_number_moves_later_at_the_same_time(self):
		when = posting_values(add_days(now_datetime(), 1))
		shop = make_warehouse("Shop").name
		row = {"item_code": self.item, "qty": 1, "basic_rate": 10, "serial_no": self.serial_number}
		movements = [
			movement_values("Material Issue", [{**row, "s_warehouse": "Stores"}]),
			movement_values("Material Receipt", [{**row, "t_warehouse": shop}]),
			movement_values("Material Issue", [{**row, "s_warehouse": shop}]),
		]
		issue, *_later = [frappe.get_doc({**values, **when}).insert().submit() for values in movements]

		self.assertRaisesRegex(frappe.ValidationError, "has later transactions", issue.cancel)

	def test_item_cannot_change(self):
		serial = frappe.get_doc("Books Serial No", self.serial_number)
		serial.item_code = make_serial_item()

		self.assertRaises(frappe.CannotChangeConstantError, serial.save)

	def test_serial_number_cannot_be_renamed(self):
		self.assertRaisesRegex(
			frappe.ValidationError,
			"not allowed to be renamed",
			frappe.rename_doc,
			"Books Serial No",
			self.serial_number,
			unique_name("SER"),
		)


def make_serial_item():
	return make_item(
		make_account("Income", root_type="Income").name,
		make_account("Received", root_type="Liability").name,
		is_stock_item=1,
		has_serial_no=1,
	).name
