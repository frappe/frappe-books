import frappe
from frappe.tests import IntegrationTestCase

from frappe_books.frappe_books.doctype.books_delivery_note.test_books_delivery_note import (
	make_batch,
	seed_stock,
)
from frappe_books.patches import link_return_rows_to_original_rows
from frappe_books.returns import map_return, unreturned_quantities
from frappe_books.tests.accounting import (
	make_account,
	make_customer,
	make_invoice,
	make_item,
	set_company_value,
)


class IntegrationTestInvoiceReturns(IntegrationTestCase):
	def setUp(self):
		self.receivable = make_account("Return Receivable", account_type="Receivable")
		self.income = make_account("Return Income", root_type="Income", account_type="Income Account")
		self.received = make_account("Return Received", root_type="Liability").name
		self.party = make_customer(self.receivable.name)

	def test_a_credit_note_returns_only_the_batches_the_invoice_sold(self):
		item = make_item(self.income.name, self.received, is_stock_item=1, has_batch_no=1).name
		sold, unsold = make_batch(item), make_batch(item)
		frappe.db.set_single_value("Books Defaults", "delivery_note_location", "Stores")
		seed_stock(item, quantity=2, rate=10, batch=sold)
		invoice = self._submitted_invoice(item, batch_no=sold)

		credit_note = map_return(invoice.doctype, invoice.name)
		credit_note.items[0].batch_no = unsold

		self.assertRaisesRegex(frappe.ValidationError, "exceed the quantity of 0", credit_note.insert)

	def test_a_credit_note_returns_only_serial_numbers_sold_and_not_yet_returned(self):
		item = make_item(self.income.name, self.received, is_stock_item=1, has_serial_no=1).name
		invoice = self._submitted_invoice(item, serial_no="S-1\nS-2")
		partial = map_return(invoice.doctype, invoice.name)
		partial.items[0].update({"qty": -1, "serial_no": "S-1"})
		partial.insert().submit()

		for serial_number, message in (("S-1", "is already returned"), ("S-9", "is not in")):
			with self.subTest(serial_number=serial_number):
				credit_note = map_return(invoice.doctype, invoice.name)
				credit_note.items[0].serial_no = serial_number
				self.assertRaisesRegex(frappe.ValidationError, message, credit_note.insert)

	def test_a_return_saved_with_an_empty_batch_counts_as_returned(self):
		item = make_item(self.income.name, self.received, is_stock_item=1).name
		invoice = self._submitted_invoice(item)
		partial = map_return(invoice.doctype, invoice.name)
		partial.items[0].update({"qty": -1, "batch_no": ""})
		partial.insert().submit()

		remaining = map_return(invoice.doctype, invoice.name)

		self.assertEqual([row.qty for row in remaining.items], [-1])

	def test_a_return_credits_an_item_at_most_at_its_sold_rate(self):
		expense = make_account("Return Expense", root_type="Expense", account_type="Expense Account").name
		set_company_value("default_discount_account", expense)
		item = make_item(self.income.name, expense).name
		invoice = self._submitted_invoice(item, discount_percentage=50)

		for changes in ({"discount_percentage": 0, "discount_amount": 0}, {"price_list_rate": 300}):
			with self.subTest(changes=changes):
				credit_note = map_return(invoice.doctype, invoice.name)
				credit_note.items[0].update({"qty": -1, **changes})
				self.assertRaisesRegex(
					frappe.ValidationError,
					"cannot be returned at more than it was sold for",
					credit_note.insert,
				)

		credit_note = map_return(invoice.doctype, invoice.name).insert()
		self.assertEqual(credit_note.grand_total, -100)

	def test_a_return_row_without_a_rate_takes_the_rate_it_was_sold_at(self):
		expense = make_account("Return Expense", root_type="Expense", account_type="Expense Account").name
		item = make_item(self.income.name, expense, standard_rate=100).name
		invoice = self._submitted_invoice(item)
		frappe.db.set_value("Books Item", item, "standard_rate", 80)

		credit_note = map_return(invoice.doctype, invoice.name)
		credit_note.items[0].price_list_rate = None
		credit_note.insert()

		self.assertEqual((credit_note.items[0].price_list_rate, credit_note.grand_total), (100, -200))

	def test_a_new_invoice_cannot_be_saved_as_returned(self):
		expense = make_account("Return Expense", root_type="Expense", account_type="Expense Account").name
		item = make_item(self.income.name, expense).name
		invoice = make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			item,
			self.income.name,
			is_fully_returned=1,
			items=[{"item_code": item, "price_list_rate": 100, "qty": 2}],
		).submit()

		self.assertEqual(invoice.db_get("is_fully_returned"), 0)
		self.assertEqual([row.qty for row in map_return(invoice.doctype, invoice.name).items], [-2])

	def test_a_return_takes_back_what_each_row_has_left(self):
		invoice = self._invoice_of_one_item_at_two_rates()
		first = map_return(invoice.doctype, invoice.name)
		first.set("items", first.items[:1])
		first.insert().submit()

		second = map_return(invoice.doctype, invoice.name)

		# The row at 50 is left, not the first row of the item, at 100.
		self.assertEqual(
			[(row.qty, row.price_list_rate, row.sales_invoice_item) for row in second.items],
			[(-1, 50, invoice.items[1].name)],
		)
		second.insert().submit()
		self.assertEqual(invoice.db_get("is_fully_returned"), 1)

	def test_an_invoice_with_nothing_left_to_return_maps_no_return(self):
		invoice = self._invoice_of_one_item_at_two_rates()
		for row in invoice.items:
			credit_note = map_return(invoice.doctype, invoice.name)
			credit_note.set(
				"items", [item for item in credit_note.items if item.sales_invoice_item == row.name]
			)
			credit_note.insert().submit()

		self.assertRaisesRegex(
			frappe.ValidationError,
			f"{invoice.name} is already fully returned",
			map_return,
			invoice.doctype,
			invoice.name,
		)

	def test_a_return_row_takes_back_at_most_its_original_rows_quantity_and_rate(self):
		invoice = self._invoice_of_one_item_at_two_rates()

		for changes, message in (
			({"qty": -2}, "Cannot return more than 1 of"),
			({"price_list_rate": 100}, "cannot be returned at more than it was sold for"),
		):
			with self.subTest(changes=changes):
				credit_note = map_return(invoice.doctype, invoice.name)
				credit_note.set("items", credit_note.items[1:])
				credit_note.items[0].update(changes)
				self.assertRaisesRegex(frappe.ValidationError, message, credit_note.insert)

	def test_unlinked_returned_rows_take_from_their_items_rows_in_order(self):
		invoice = self._invoice_of_one_item_at_two_rates()
		first, second = invoice.items
		unlinked = frappe._dict(item_code=first.item_code, batch_no=None, stock_qty=-1)
		linked = frappe._dict(unlinked, sales_invoice_item=first.name)

		for returned, expected in (([unlinked], [0, 1]), ([linked, unlinked], [0, 0])):
			with self.subTest(returned=returned):
				left = unreturned_quantities(invoice, returned)
				self.assertEqual([left[first.name], left[second.name]], expected)

	def test_the_patch_links_old_return_rows_only_to_the_one_row_of_their_item(self):
		expense = make_account("Return Expense", root_type="Expense", account_type="Expense Account").name
		single = self._submitted_invoice(make_item(self.income.name, expense).name)
		double = self._invoice_of_one_item_at_two_rates()
		returns = [
			map_return(invoice.doctype, invoice.name).insert().submit() for invoice in (single, double)
		]
		rows = {"parent": ["in", [credit_note.name for credit_note in returns]]}
		frappe.db.set_value("Books Sales Invoice Item", rows, "sales_invoice_item", None)

		link_return_rows_to_original_rows.execute()

		self.assertEqual(
			[row.db_get("sales_invoice_item") for row in returns[0].items], [single.items[0].name]
		)
		self.assertEqual([row.db_get("sales_invoice_item") for row in returns[1].items], [None, None])

	def _invoice_of_one_item_at_two_rates(self):
		expense = make_account("Return Expense", root_type="Expense", account_type="Expense Account").name
		item = make_item(self.income.name, expense).name
		row = {"item_code": item, "income_account": self.income.name, "qty": 1}
		return make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			item,
			self.income.name,
			make_auto_stock_transfer=0,
			items=[{**row, "price_list_rate": 100}, {**row, "price_list_rate": 50}],
		).submit()

	def _submitted_invoice(self, item, **row):
		return make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			item,
			self.income.name,
			make_auto_stock_transfer=0,
			items=[
				{
					"item_code": item,
					"income_account": self.income.name,
					"price_list_rate": 100,
					"qty": 2,
					**row,
				}
			],
		).submit()
