from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase

from frappe_books.accounting.returns import map_return
from frappe_books.frappe_books.doctype.books_shipment.test_books_shipment import make_batch, seed_stock
from frappe_books.patches import link_return_rows_to_original_rows
from frappe_books.tests.accounting import make_account, make_invoice, make_item, make_party, make_tax


class IntegrationTestInvoiceReturns(IntegrationTestCase):
	def setUp(self):
		self.receivable = make_account("Return Receivable", account_type="Receivable")
		self.income = make_account("Return Income", root_type="Income", account_type="Income Account")
		self.received = make_account("Return Received", root_type="Liability").name
		self.party = make_party(self.receivable.name)

	def test_a_credit_note_returns_only_the_batches_the_invoice_sold(self):
		item = make_item(self.income.name, self.received, track_item=1, has_batch=1).name
		sold, unsold = make_batch(item), make_batch(item)
		frappe.db.set_single_value("Books Defaults", "shipment_location", "Stores")
		seed_stock(item, quantity=2, rate=10, batch=sold)
		invoice = self._submitted_invoice(item, batch=sold)

		credit_note = map_return(invoice.doctype, invoice.name)
		credit_note.items[0].batch = unsold

		self.assertRaisesRegex(frappe.ValidationError, "exceed the quantity of 0", credit_note.insert)

	def test_a_credit_note_returns_only_serial_numbers_sold_and_not_yet_returned(self):
		item = make_item(self.income.name, self.received, track_item=1, has_serial_number=1).name
		invoice = self._submitted_invoice(item, serial_number="S-1\nS-2")
		partial = map_return(invoice.doctype, invoice.name)
		partial.items[0].update({"quantity": -1, "serial_number": "S-1"})
		partial.insert().submit()

		for serial_number, message in (("S-1", "is already returned"), ("S-9", "is not in")):
			with self.subTest(serial_number=serial_number):
				credit_note = map_return(invoice.doctype, invoice.name)
				credit_note.items[0].serial_number = serial_number
				self.assertRaisesRegex(frappe.ValidationError, message, credit_note.insert)

	def test_a_return_saved_with_an_empty_batch_counts_as_returned(self):
		item = make_item(self.income.name, self.received, track_item=1).name
		invoice = self._submitted_invoice(item)
		partial = map_return(invoice.doctype, invoice.name)
		partial.items[0].update({"quantity": -1, "batch": ""})
		partial.insert().submit()

		remaining = map_return(invoice.doctype, invoice.name)

		self.assertEqual([row.quantity for row in remaining.items], [-1])

	def test_a_return_row_without_a_rate_takes_the_rate_it_was_sold_at(self):
		expense = make_account("Return Expense", root_type="Expense", account_type="Expense Account").name
		item = make_item(self.income.name, expense, rate=100).name
		invoice = self._submitted_invoice(item)
		frappe.db.set_value("Books Item", item, "rate", 80)

		credit_note = map_return(invoice.doctype, invoice.name)
		credit_note.items[0].rate = None
		credit_note.insert()

		self.assertEqual((credit_note.items[0].rate, credit_note.grand_total), (100, -200))

	def test_a_few_grams_of_an_item_sold_by_the_kilogram_can_come_back(self):
		expense = make_account("Return Expense", root_type="Expense", account_type="Expense Account").name
		tax = make_tax(make_account("Return Tax", root_type="Liability").name, rate=18).name
		item = make_item(self.income.name, expense, tax, unit="Kg").name
		invoice = self._submitted_invoice(item, rate="5.79", quantity="2.354")

		credit_note = map_return(invoice.doctype, invoice.name)
		credit_note.items[0].update({"quantity": "-0.001", "transfer_quantity": None})
		credit_note.insert()

		# A gram rounds to a cent, more per kilogram than 16.08 for 2.354 kg, but at the rate it was sold at.
		self.assertEqual(
			(credit_note.items[0].rate, credit_note.grand_total), (Decimal("5.79"), Decimal("-0.01"))
		)

	def test_a_return_takes_back_what_each_row_has_left(self):
		invoice = self._invoice_of_one_item_at_two_rates()
		first = map_return(invoice.doctype, invoice.name)
		first.set("items", first.items[:1])
		first.insert().submit()

		second = map_return(invoice.doctype, invoice.name)

		# The row at 50 is left, not the first row of the item, at 100.
		self.assertEqual(
			[(row.quantity, row.rate, row.return_against_row) for row in second.items],
			[(-1, 50, invoice.items[1].name)],
		)
		second.insert().submit()
		self.assertEqual(invoice.db_get("is_fully_returned"), 1)

	def test_a_return_row_takes_back_at_most_its_original_rows_quantity_and_rate(self):
		invoice = self._invoice_of_one_item_at_two_rates()

		for changes, message in (
			({"quantity": -2}, "Cannot return more than 1 of"),
			({"rate": 100}, "cannot be returned at more than it was sold for"),
		):
			with self.subTest(changes=changes):
				credit_note = map_return(invoice.doctype, invoice.name)
				credit_note.set("items", credit_note.items[1:])
				credit_note.items[0].update(changes)
				self.assertRaisesRegex(frappe.ValidationError, message, credit_note.insert)

	def test_a_return_row_takes_its_original_rows_fixed_discount(self):
		frappe.db.set_single_value("Books Accounting Settings", "discount_account", self.received)
		discounts = [{"set_item_discount_amount": 1, "item_discount_amount": amount} for amount in (40, 10)]
		invoice = self._invoice_of_one_item_at_two_rates(*discounts)

		credit_note = map_return(invoice.doctype, invoice.name)
		credit_note.set("items", credit_note.items[:1])
		credit_note.insert()

		self.assertEqual(credit_note.items[0].item_discount_amount, 40)

	def test_the_patch_links_old_return_rows_only_to_the_one_row_of_their_item(self):
		expense = make_account("Return Expense", root_type="Expense", account_type="Expense Account").name
		single = self._submitted_invoice(make_item(self.income.name, expense).name)
		double = self._invoice_of_one_item_at_two_rates()
		returns = [
			map_return(invoice.doctype, invoice.name).insert().submit() for invoice in (single, double)
		]
		rows = {"parent": ["in", [credit_note.name for credit_note in returns]]}
		frappe.db.set_value("Books Sales Invoice Item", rows, "return_against_row", None)

		link_return_rows_to_original_rows.execute()

		self.assertEqual(
			[row.db_get("return_against_row") for row in returns[0].items], [single.items[0].name]
		)
		self.assertEqual([row.db_get("return_against_row") for row in returns[1].items], [None, None])

	def _invoice_of_one_item_at_two_rates(self, first=None, second=None):
		expense = make_account("Return Expense", root_type="Expense", account_type="Expense Account").name
		item = make_item(self.income.name, expense).name
		row = {"item": item, "account": self.income.name, "quantity": 1}
		return make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			item,
			self.income.name,
			make_auto_stock_transfer=0,
			items=[{**row, "rate": 100, **(first or {})}, {**row, "rate": 50, **(second or {})}],
		).submit()

	def _submitted_invoice(self, item, **row):
		return make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			item,
			self.income.name,
			make_auto_stock_transfer=0,
			items=[{"item": item, "account": self.income.name, "rate": 100, "quantity": 2, **row}],
		).submit()
