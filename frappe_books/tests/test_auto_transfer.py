"""Integration coverage for invoice-driven stock transfers."""

import re
from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime

from frappe_books.frappe_books.doctype.books_delivery_note.books_delivery_note import (
	make_return as make_delivery_note_return,
)
from frappe_books.frappe_books.doctype.books_delivery_note.books_delivery_note import (
	make_sales_invoice as make_delivery_note_invoice,
)
from frappe_books.frappe_books.doctype.books_pos_opening_entry.test_books_pos_opening_entry import (
	start_pos_shift,
)
from frappe_books.frappe_books.doctype.books_purchase_invoice.books_purchase_invoice import (
	make_purchase_receipt,
)
from frappe_books.frappe_books.doctype.books_purchase_invoice.books_purchase_invoice import (
	make_return as make_purchase_return,
)
from frappe_books.frappe_books.doctype.books_purchase_receipt.books_purchase_receipt import (
	make_purchase_invoice as make_receipt_invoice,
)
from frappe_books.frappe_books.doctype.books_sales_invoice.books_sales_invoice import make_delivery_note
from frappe_books.frappe_books.doctype.books_sales_invoice.books_sales_invoice import (
	make_return as make_sales_return,
)
from frappe_books.frappe_books.doctype.books_stock_entry.test_books_stock_entry import (
	make_movement,
)
from frappe_books.inventory.invoice_transfer import SOURCE_LINK_FIELDS, TRANSFER_DOCTYPES
from frappe_books.tests.accounting import (
	foreign_currency,
	ledger_entries,
	make_account,
	make_customer,
	make_invoice,
	make_item,
	make_number_series,
	make_supplier,
	make_warehouse,
	post_as_before_net_rows,
	posting_values,
	set_company_value,
	set_inventory_accounts,
	stock_quantity,
	unique_name,
)
from frappe_books.tests.test_units import make_uom


class IntegrationTestAutoTransfer(IntegrationTestCase):
	def test_pos_delivery_note_uses_pos_inventory(self):
		self._check_pos_inventory(use_profile=False)

	def test_pos_delivery_note_uses_profile_inventory(self):
		self._check_pos_inventory(use_profile=True)

	def test_pos_delivery_note_still_rejects_insufficient_inventory(self):
		invoice, item, location = self._make_pos_invoice(use_profile=True, opening_quantity=1)
		with self.assertRaisesRegex(
			frappe.ValidationError, f"in {location.name}. Available: 1; required: 2."
		):
			invoice.submit()
		self.assertEqual(stock_quantity(item.name, location.name), 1)
		self.assertEqual(stock_quantity(item.name, "Stores"), 0)

	def test_pos_sale_of_an_item_out_of_stock_is_refused_as_the_pos_says(self):
		invoice, item, location = self._make_pos_invoice(use_profile=False)
		make_movement(
			"Material Issue",
			[{"item_code": item.name, "s_warehouse": location.name, "qty": 5, "basic_rate": 10}],
		).submit()

		message = f"Insufficient stock for {item.name} in {location.name}. Available: 0;"
		self.assertRaisesRegex(frappe.ValidationError, re.escape(message), invoice.submit)

	def test_pos_sale_without_a_location_asks_for_the_pos_inventory(self):
		invoice, _item, _location = self._make_pos_invoice(use_profile=False)
		frappe.db.set_single_value("Books POS Settings", "warehouse", None)
		frappe.db.set_single_value("Books Defaults", "delivery_note_location", None)

		self.assertRaisesRegex(
			frappe.ValidationError, "POS Warehouse is not set. Please set it on POS Settings", invoice.submit
		)

	def test_pos_sale_preview_fills_serial_numbers_in_stock_at_the_pos(self):
		invoice, item, location = self._make_pos_invoice(use_profile=False)
		frappe.db.set_value("Books Item", item.name, "has_serial_no", 1)
		serial_numbers = sorted(unique_name("SN") for _ in range(3))
		row = {"item_code": item.name, "t_warehouse": location.name, "qty": 3, "basic_rate": 10}
		make_movement("Material Receipt", [{**row, "serial_no": "\n".join(serial_numbers)}]).submit()
		invoice.items[0].qty = 1
		invoice.items[0].serial_no = serial_numbers[0]
		invoice.append("items", {"item_code": item.name, "qty": 2})

		invoice.preview()

		self.assertEqual(invoice.items[1].serial_no, "\n".join(serial_numbers[1:]))

	def test_pos_invoice_submit_rejects_serial_numbers_out_of_stock(self):
		invoice, item, _location = self._make_pos_invoice(use_profile=False)
		frappe.db.set_value("Books Item", item.name, "has_serial_no", 1)
		serial_numbers = [unique_name("SN") for _ in range(2)]
		invoice.items[0].serial_no = "\n".join(serial_numbers)
		invoice.save()

		self.assertRaisesRegex(
			frappe.ValidationError, f"{serial_numbers[0]} is not available", invoice.submit
		)

	def test_invoice_rows_follow_the_serial_number_rules(self):
		invoice, item = self._sales_invoice()
		frappe.db.set_value("Books Item", item, "has_serial_no", 1)
		shipped, kept, other = (unique_name("SN") for _ in range(3))
		row = {"item_code": item, "t_warehouse": "Stores", "qty": 3, "basic_rate": 10}
		make_movement("Material Receipt", [{**row, "serial_no": f"{shipped}\n{kept}\n{other}"}]).submit()
		make_movement(
			"Material Issue",
			[{"item_code": item, "s_warehouse": "Stores", "qty": 1, "basic_rate": 10, "serial_no": shipped}],
		).submit()
		plain_invoice, plain_item = self._sales_invoice()

		cases = [
			(invoice, kept, "Need 2 Serial Numbers"),
			(invoice, f"{kept}\n{shipped}", f"{shipped} has already left stock"),
			(plain_invoice, f"{kept}\n{other}", f"Item {plain_item} does not use serial numbers"),
		]
		for rows_invoice, serial_numbers, message in cases:
			with self.subTest(message=message):
				self.assertRaisesRegex(
					frappe.ValidationError, message, save_serial_numbers, rows_invoice, serial_numbers
				)

		frappe.db.set_value("Books Item", plain_item, "has_serial_no", 1)
		self.assertRaisesRegex(
			frappe.ValidationError,
			"belongs to another item",
			save_serial_numbers,
			plain_invoice,
			f"{kept}\n{other}",
		)
		save_serial_numbers(invoice, f"{kept}\n{other}")

	def test_sales_invoice_creates_and_cancels_delivery_note(self):
		invoice, item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.submit()

		shipment = made_transfer(invoice)
		self.assertEqual(shipment.docstatus, 1)
		self.assertEqual(stock_quantity(item, "Stores"), 3)
		invoice.reload()
		self.assertEqual([invoice.stock_not_transferred, invoice.items[0].delivered_qty], [0, 2])

		invoice.cancel()
		self.assertEqual(frappe.db.get_value("Books Delivery Note", shipment.name, "docstatus"), 2)
		self.assertEqual(stock_quantity(item, "Stores"), 5)

	def test_invoice_cancel_takes_back_what_it_shipped_beside_the_delivery_note_it_bills(self):
		_draft, billed_item = self._sales_invoice()
		invoice, item = self._sales_invoice()
		shipment = frappe.get_doc(
			{
				"doctype": "Books Delivery Note",
				"customer": invoice.customer,
				"items": [{"item_code": billed_item, "warehouse": "Stores", "qty": 2, "rate": 10}],
			}
		).insert()
		shipment.submit()
		billing = make_delivery_note_invoice(shipment.name)
		billing.append("items", {"item_code": item, "qty": 1, "price_list_rate": 10})
		billing.update({"make_auto_stock_transfer": 1, "make_auto_payment": 0})
		billing.insert().submit()
		self.assertEqual(stock_quantity(item, "Stores"), 4)

		billing.cancel()

		self.assertEqual(stock_quantity(item, "Stores"), 5)
		self.assertEqual(frappe.db.get_value("Books Delivery Note", shipment.name, "docstatus"), 1)

	def test_delivery_note_made_from_an_invoice_links_its_rows_and_is_billed(self):
		invoice, _item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.submit()

		shipment = made_transfer(invoice)

		self.assertEqual(
			[(row.against_sales_invoice, row.si_detail) for row in shipment.items],
			[(invoice.name, invoice.items[0].name)],
		)
		self.assertEqual((shipment.per_billed, shipment.status), (100, "Completed"))
		self.assertRaisesRegex(
			frappe.ValidationError, "made from invoice", make_delivery_note_invoice, shipment.name
		)

	def test_receipt_made_from_an_invoice_links_its_rows_and_is_billed(self):
		invoice, _item = self._purchase_invoice(make_auto_stock_transfer=1)
		invoice.submit()

		receipt = made_transfer(invoice)

		self.assertEqual(
			[(row.purchase_invoice, row.purchase_invoice_item) for row in receipt.items],
			[(invoice.name, invoice.items[0].name)],
		)
		self.assertEqual((receipt.per_billed, receipt.status), (100, "Completed"))
		self.assertRaisesRegex(
			frappe.ValidationError, "made from invoice", make_receipt_invoice, receipt.name
		)

	def test_a_zero_value_invoice_posts_no_ledger_entries_and_still_moves_stock(self):
		for make in (self._sales_invoice, self._purchase_invoice):
			with self.subTest(make=make.__name__):
				invoice, _item = make(make_auto_stock_transfer=1)
				invoice.items[0].update(
					{
						"price_list_rate": 0,
						"is_manual_rate": 1,
						"discount_percentage": 0,
						"discount_amount": 0,
					}
				)
				invoice.save().submit()

				self.assertEqual(ledger_entries(invoice.doctype, invoice.name), [])
				self.assertEqual(invoice.db_get("status"), "Paid")
				self.assertEqual(made_transfer(invoice).docstatus, 1)

	def test_a_duplicate_delivery_note_is_not_linked_to_the_invoice(self):
		invoice, _item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.submit()

		shipment = made_transfer(invoice)
		# /books copies a document without the fields its DocType marks no_copy.
		duplicate = frappe.copy_doc(shipment, ignore_no_copy=False)

		row = duplicate.items[0]
		self.assertEqual((row.against_sales_invoice, row.si_detail, row.qty), (None, None, 2))

	def test_invoice_submit_stores_its_own_quantity_to_transfer(self):
		invoice, _item = self._sales_invoice()
		invoice.stock_not_transferred = 0
		invoice.items[0].delivered_qty = 2
		invoice.save().submit()

		self.assertEqual([invoice.stock_not_transferred, invoice.items[0].delivered_qty], [2, 0])
		invoice.reload()
		self.assertEqual([invoice.stock_not_transferred, invoice.items[0].delivered_qty], [2, 0])

	def test_invoice_rows_follow_the_item_batch_rule(self):
		invoice, item = self._sales_invoice()
		frappe.db.set_value("Books Item", item, "has_batch_no", 1)

		self.assertRaisesRegex(frappe.ValidationError, "Please select a batch first", invoice.save)

	def test_return_without_original_transfer_does_not_ship_again(self):
		original, item = self._sales_invoice()
		original.submit()
		return_invoice = frappe.get_doc(
			{
				"doctype": original.doctype,
				"customer": original.customer,
				"debit_to": original.debit_to,
				"return_against": original.name,
				"make_auto_stock_transfer": 1,
				"items": [{"item_code": item, "price_list_rate": 100, "qty": -2, "discount_percentage": 10}],
			}
		).insert()

		self.assertRaisesRegex(frappe.ValidationError, "no stock transfer to return", return_invoice.submit)
		self.assertEqual(stock_quantity(item, "Stores"), 5)

	def test_invoice_cancel_keeps_a_delivery_note_that_has_a_return(self):
		invoice, _item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.submit()
		shipment = made_transfer(invoice)
		return_delivery_note = make_delivery_note_return(shipment.name)
		return_delivery_note.items[0].update({"qty": -1, "stock_qty": -1})
		return_delivery_note.insert().submit()

		self.assertRaises(frappe.LinkExistsError, invoice.cancel)

	def test_delivery_note_takes_the_invoice_discount_per_unit_in_the_company_currency(self):
		invoice, _item = self._sales_invoice(currency=foreign_currency(), conversion_rate=1.2345)
		invoice.submit()

		# The row's discount of 10 is 12.345 in the company currency.
		self.assertEqual(make_delivery_note(invoice.name).items[0].discount_amount, Decimal("12.345"))

	def test_delivery_note_made_from_an_invoice_ships_its_rows_items(self):
		_draft, other_item = self._sales_invoice()
		invoice, _item = self._sales_invoice()
		invoice.submit()
		shipment = make_delivery_note(invoice.name)
		shipment.items[0].item_code = other_item

		self.assertRaisesRegex(
			frappe.ValidationError, "must have the item and unit of its row", shipment.insert().submit
		)

	def test_delivery_note_made_from_an_invoice_ships_only_its_rows(self):
		other, _other_item = self._sales_invoice()
		invoice, _item = self._sales_invoice()
		invoice.submit()
		shipment = make_delivery_note(invoice.name)
		shipment.items[0].si_detail = other.items[0].name

		self.assertRaisesRegex(frappe.ValidationError, f"is not in {invoice.name}", shipment.insert().submit)

	def test_delivery_note_made_from_an_invoice_ships_its_rows_unit(self):
		invoice, _item, _box = self._submitted_box_invoice()
		shipment = make_delivery_note(invoice.name)
		shipment.items[0].update({"uom": shipment.items[0].stock_uom, "qty": 2})

		self.assertRaisesRegex(
			frappe.ValidationError, "must have the item and unit of its row", shipment.insert().submit
		)

	def test_delivery_note_made_from_an_invoice_keeps_its_rows_unit_conversion(self):
		invoice, item, box = self._submitted_box_invoice()
		self._set_box_conversion(item, box, 4)

		shipment = make_delivery_note(invoice.name).insert().submit()

		row = shipment.items[0]
		self.assertEqual((row.conversion_factor, row.stock_qty), (2, 2))

	def test_delivery_note_row_linked_to_an_invoice_row_names_the_invoice(self):
		invoice, _item, _box = self._submitted_box_invoice()
		shipment = make_delivery_note(invoice.name)
		shipment.items[0].update({"against_sales_invoice": None, "conversion_factor": 5})
		shipment.insert()

		self.assertEqual(shipment.items[0].conversion_factor, 2)
		self.assertRaisesRegex(frappe.ValidationError, "Row #1: Set", shipment.submit)

	def test_invoice_made_from_a_delivery_note_bills_its_customer(self):
		invoice, item = self._sales_invoice()
		shipment = frappe.get_doc(
			{
				"doctype": "Books Delivery Note",
				"customer": invoice.customer,
				"items": [{"item_code": item, "warehouse": "Stores", "qty": 2, "rate": 10}],
			}
		).insert()
		shipment.submit()
		billing = make_delivery_note_invoice(shipment.name)
		billing.customer = make_customer(invoice.debit_to).name

		self.assertRaisesRegex(frappe.ValidationError, "must use its party", billing.insert().submit)

	def test_auto_transfer_requires_a_default_location(self):
		invoice, _item = self._sales_invoice(make_auto_stock_transfer=1)
		frappe.db.set_single_value("Books Defaults", "delivery_note_location", None)

		self.assertRaisesRegex(frappe.ValidationError, "Set Delivery Note Warehouse", invoice.submit)

	def test_delivery_note_maps_only_what_the_invoice_has_not_shipped(self):
		invoice, item = self._sales_invoice(currency=foreign_currency(), conversion_rate=2)
		invoice.submit()
		first = make_delivery_note(invoice.name)
		first.items[0].update({"qty": 1, "stock_qty": 1})
		first.insert().submit()

		shipment = make_delivery_note(invoice.name)

		self.assertEqual(
			(shipment.items[0].against_sales_invoice, shipment.return_against), (invoice.name, None)
		)
		# The invoice row's rate is net of its 10% discount, in the company currency.
		self.assertEqual(
			[
				(row.item_code, row.qty, row.rate, row.discount_amount, row.warehouse)
				for row in shipment.items
			],
			[(item, 1, 180, 20, "Stores")],
		)
		shipment.insert().submit()
		self.assertRaisesRegex(frappe.ValidationError, "no stock left", make_delivery_note, invoice.name)

	def test_delivery_note_uses_the_defaults_series(self):
		series = make_number_series("DeliveryNote")
		frappe.db.set_single_value("Books Defaults", "delivery_note_number_series", series)
		invoice, _item = self._sales_invoice()
		invoice.submit()

		shipment = make_delivery_note(invoice.name)

		self.assertIsNone(shipment.naming_series)
		self.assertTrue(shipment.insert().name.startswith(series), shipment.name)

	def test_receipt_of_a_return_returns_against_the_original_receipt(self):
		invoice, _item = self._purchase_invoice(make_auto_stock_transfer=1)
		invoice.submit()
		purchase_return = make_purchase_return(invoice.name)
		purchase_return.make_auto_stock_transfer = 0
		purchase_return.insert().submit()

		receipt = make_purchase_receipt(purchase_return.name)

		self.assertEqual(receipt.return_against, made_transfer(invoice).name)
		self.assertEqual([row.qty for row in receipt.items], [-2])

	def test_return_delivery_note_reverses_the_delivery_note_made_by_hand(self):
		invoice, _item = self._sales_invoice()
		invoice.submit()
		shipment = make_delivery_note(invoice.name).insert()
		shipment.submit()
		credit_note = make_sales_return(invoice.name)
		credit_note.insert().submit()

		self.assertEqual(make_delivery_note(credit_note.name).return_against, shipment.name)

	def test_return_takes_stock_back_to_each_delivery_note_that_shipped_it(self):
		invoice, item = self._sales_invoice()
		shipments = self._ship_one_at_a_time(invoice)
		credit_note = make_sales_return(invoice.name)
		credit_note.make_auto_stock_transfer = 1
		credit_note.insert().submit()

		returned = frappe.get_all(
			"Books Delivery Note",
			filters={"return_against": ["in", shipments], "docstatus": 1},
			pluck="return_against",
		)
		self.assertEqual(sorted(returned), sorted(shipments))
		self.assertEqual(stock_quantity(item, "Stores"), 5)
		credit_note.cancel()
		self.assertEqual(stock_quantity(item, "Stores"), 3)

	def test_return_takes_stock_back_to_the_delivery_note_that_shipped_its_row(self):
		invoice, item = self._sales_invoice()
		box = make_uom("Box")
		self._set_box_conversion(item, box, 2)
		invoice.items[0].update({"uom": box, "qty": 1})
		invoice.append(
			"items", {"item_code": item, "qty": 1, "income_account": invoice.items[0].income_account}
		)
		invoice.save().submit()
		boxes = make_delivery_note(invoice.name)
		boxes.set("items", boxes.items[:1])
		boxes.insert().submit()
		units = make_delivery_note(invoice.name).insert().submit()

		credit_note = make_sales_return(invoice.name)
		credit_note.set("items", credit_note.items[1:])
		credit_note.make_auto_stock_transfer = 1
		credit_note.insert().submit()

		self.assertEqual(made_transfer(credit_note).return_against, units.name)

	def test_return_takes_stock_back_to_the_warehouse_it_left(self):
		invoice, item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.submit()
		other = make_warehouse("Other Shelf").name
		frappe.db.set_single_value("Books Defaults", "delivery_note_location", other)

		credit_note = make_sales_return(invoice.name)
		credit_note.make_auto_stock_transfer = 1
		credit_note.insert().submit()

		self.assertEqual(stock_quantity(item, "Stores"), 5)
		self.assertEqual(stock_quantity(item, other), 0)

	def test_return_needs_no_default_warehouse_for_the_stock_it_takes_back(self):
		invoice, item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.submit()
		frappe.db.set_single_value("Books Defaults", "delivery_note_location", None)

		credit_note = make_sales_return(invoice.name)
		credit_note.make_auto_stock_transfer = 1
		credit_note.insert().submit()

		self.assertEqual(stock_quantity(item, "Stores"), 5)

	def test_delivery_note_of_a_return_takes_back_one_delivery_note_at_a_time(self):
		invoice, _item = self._sales_invoice()
		shipments = self._ship_one_at_a_time(invoice)
		credit_note = make_sales_return(invoice.name)
		credit_note.insert().submit()

		for shipment in shipments:
			returned = make_delivery_note(credit_note.name)
			self.assertEqual((returned.return_against, [row.qty for row in returned.items]), (shipment, [-1]))
			returned.insert().submit()

	def test_return_takes_back_the_serial_numbers_its_delivery_note_picked(self):
		invoice, item = self._sales_invoice(make_auto_stock_transfer=1)
		frappe.db.set_value("Books Item", item, "has_serial_no", 1)
		serials = "\n".join(unique_name("SN") for _ in range(2))
		row = {"item_code": item, "t_warehouse": "Stores", "qty": 2, "basic_rate": 10, "serial_no": serials}
		make_movement("Material Receipt", [row]).submit()
		# The sale ships after the serial numbers arrive.
		invoice.update(posting_values(now_datetime())).save().submit()
		shipped = made_transfer(invoice).items[0].serial_no.splitlines()

		first = make_sales_return(invoice.name)
		first.items[0].update({"qty": -1, "stock_qty": -1})
		first.insert().submit()
		self.assertEqual(made_transfer(first).items[0].serial_no, shipped[0])

		second = make_sales_return(invoice.name)
		second.items[0].serial_no = unique_name("SN")
		self.assertRaisesRegex(frappe.ValidationError, "is not in", second.insert)
		second.items[0].serial_no = shipped[1]
		second.insert().submit()
		self.assertEqual(made_transfer(second).items[0].serial_no, shipped[1])

	def test_purchase_return_takes_back_the_serial_numbers_its_receipt_made(self):
		invoice, item = self._purchase_invoice(make_auto_stock_transfer=1)
		frappe.db.set_value("Books Item", item, {"has_serial_no": 1, "serial_no_series": unique_name("PSN")})
		invoice.submit()
		received = made_transfer(invoice).items[0].serial_no.splitlines()

		purchase_return = make_purchase_return(invoice.name)
		purchase_return.items[0].update({"qty": -1, "stock_qty": -1})
		purchase_return.insert().submit()

		self.assertEqual(made_transfer(purchase_return).items[0].serial_no, received[0])

	def test_invoice_cancel_names_its_return_before_the_return_delivery_note(self):
		invoice, _item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.submit()
		credit_note = make_sales_return(invoice.name).insert()
		credit_note.submit()

		self.assertRaisesRegex(
			frappe.LinkExistsError,
			f"Cancel the returns of {invoice.name} first: {credit_note.name}",
			invoice.cancel,
		)

	def test_invoice_cancel_names_the_delivery_note_made_from_it_to_cancel_first(self):
		invoice, _item = self._sales_invoice()
		invoice.submit()
		shipment = make_delivery_note(invoice.name).insert()
		shipment.submit()

		self.assertRaisesRegex(
			frappe.LinkExistsError,
			f"Cancel the stock transfers of {invoice.name} first: {shipment.name}",
			invoice.cancel,
		)

	def _ship_one_at_a_time(self, invoice):
		"""Submit the invoice and ship each unit of its two on its own delivery note."""
		invoice.submit()
		shipments = []
		for _ in range(2):
			shipment = make_delivery_note(invoice.name)
			shipment.items[0].update({"qty": 1, "stock_qty": 1})
			shipments.append(shipment.insert().submit().name)
		return shipments

	def _purchase_invoice(self, **values):
		# Inventory is on in tests, so a test asks for the automatic transfer it wants.
		values.setdefault("make_auto_stock_transfer", 0)
		payable = make_account("Map Payable", root_type="Liability", account_type="Payable")
		stock = make_account("Map Stock", account_type="Stock")
		received = make_account("Map Received", root_type="Liability")
		expense = make_account("Map Expense", root_type="Expense")
		set_company_value("default_discount_account", expense.name)
		set_inventory_accounts(stock.name, received.name, expense.name)
		frappe.db.set_single_value("Books Defaults", "purchase_receipt_location", "Stores")
		item = make_item(make_account("Income", root_type="Income").name, received.name, is_stock_item=1)
		invoice = make_invoice(
			"Books Purchase Invoice",
			make_supplier(payable.name).name,
			payable.name,
			item.name,
			received.name,
			**values,
		)
		return invoice, item.name

	def _submitted_box_invoice(self):
		"""A submitted invoice for 1 Box of 2 units."""
		invoice, item = self._sales_invoice()
		box = make_uom("Box")
		self._set_box_conversion(item, box, 2)
		invoice.items[0].update({"uom": box, "qty": 1})
		invoice.save()
		invoice.submit()
		return invoice, item, box

	def _set_box_conversion(self, item, box, factor):
		item = frappe.get_doc("Books Item", item)
		item.set("uoms", [{"uom": box, "conversion_factor": factor}])
		item.save()

	def _sales_invoice(self, currency=None, **values):
		# Inventory is on in tests, so a test asks for the automatic transfer it wants.
		values.setdefault("make_auto_stock_transfer", 0)
		receivable = make_account("Auto Receivable", account_type="Receivable")
		income = make_account("Auto Sales", root_type="Income", account_type="Income Account")
		cogs = make_account("Auto COGS", root_type="Expense", account_type="Cost of Goods Sold")
		stock = make_account("Auto Stock", account_type="Stock")
		received = make_account("Auto Received", root_type="Liability")
		set_company_value("default_discount_account", cogs.name)
		set_inventory_accounts(stock.name, received.name, cogs.name)
		frappe.db.set_single_value("Books Defaults", "delivery_note_location", "Stores")
		item = make_item(income.name, received.name, is_stock_item=1, standard_rate=10)
		make_movement(
			"Material Receipt",
			[{"item_code": item.name, "t_warehouse": "Stores", "qty": 5, "basic_rate": 10}],
		).submit()
		invoice = make_invoice(
			"Books Sales Invoice",
			make_customer(receivable.name, default_currency=currency).name,
			receivable.name,
			item.name,
			income.name,
			**values,
		)
		return invoice, item.name

	def test_a_receipt_of_a_bill_posted_before_rows_posted_net_clears_stock_received_but_not_billed(self):
		invoice, _item = self._purchase_invoice()
		invoice.submit()
		post_as_before_net_rows(invoice)

		receipt = make_purchase_receipt(invoice.name).insert().submit()

		# The bill posted its row's 200 and its discount of 20 on its own, so the receipt is worth 200.
		received = invoice.items[0].expense_account
		entries = [
			*ledger_entries(invoice.doctype, invoice.name),
			*ledger_entries(receipt.doctype, receipt.name),
		]
		balance = sum(
			Decimal(str(row.debit)) - Decimal(str(row.credit)) for row in entries if row.account == received
		)
		self.assertEqual((receipt.grand_total, balance), (200, 0))

	def test_a_receipt_made_from_a_purchase_invoice_keeps_its_rows_rate(self):
		invoice, _item = self._purchase_invoice()
		invoice.submit()
		receipt = make_purchase_receipt(invoice.name)
		# The invoice posts 2 x 100 less 10%, 90 a unit.
		receipt.items[0].rate = 100
		receipt.insert()

		self.assertRaisesRegex(frappe.ValidationError, "must keep the rate", receipt.submit)

	def test_a_receipt_of_a_purchase_in_a_unit_its_stock_quantity_rounds_in_is_made(self):
		# 1 Lb is 0.4536 Kg, stored as 0.454: the receipt's rate per Lb spreads the invoice's 1000 over that.
		invoice, _item = self._purchase_invoice(make_auto_stock_transfer=1)
		pound = make_uom("Lb")
		received = invoice.items[0].expense_account
		item = make_item(
			make_account("Income", root_type="Income").name,
			received,
			is_stock_item=1,
			stock_uom=make_uom("Kg"),
			uoms=[{"uom": pound, "conversion_factor": 0.4536}],
		)
		invoice.items[0].update(
			{
				"item_code": item.name,
				"uom": pound,
				"qty": 1,
				"price_list_rate": 1000,
				"discount_percentage": 0,
				"discount_amount": 0,
			}
		)
		invoice.save().submit()

		receipt = made_transfer(invoice)
		entries = [
			*ledger_entries(invoice.doctype, invoice.name),
			*ledger_entries(receipt.doctype, receipt.name),
		]
		balance = sum(
			Decimal(str(row.debit)) - Decimal(str(row.credit)) for row in entries if row.account == received
		)
		self.assertEqual(balance, 0)

	def test_a_discounted_purchase_and_its_receipt_clear_stock_received_but_not_billed(self):
		# 2 x 100 less 10%: the invoice and its receipt both post 180.
		invoice, _item = self._purchase_invoice(make_auto_stock_transfer=1)
		invoice.submit()
		received = invoice.items[0].expense_account
		receipt = made_transfer(invoice)
		entries = [
			*ledger_entries(invoice.doctype, invoice.name),
			*ledger_entries(receipt.doctype, receipt.name),
		]
		balance = sum(
			Decimal(str(row.debit)) - Decimal(str(row.credit)) for row in entries if row.account == received
		)
		self.assertEqual(balance, 0)

	def test_foreign_currency_receipt_uses_base_currency_rate(self):
		payable = make_account("FX Payable", root_type="Liability", account_type="Payable")
		stock = make_account("FX Stock", account_type="Stock")
		received = make_account("FX Received", root_type="Liability")
		expense = make_account("FX Expense", root_type="Expense")
		set_inventory_accounts(stock.name, received.name, expense.name)
		frappe.db.set_single_value("Books Defaults", "purchase_receipt_location", "Stores")
		item = make_item(make_account("Income", root_type="Income").name, received.name, is_stock_item=1)
		invoice = make_invoice(
			"Books Purchase Invoice",
			make_supplier(payable.name, default_currency=foreign_currency()).name,
			payable.name,
			item.name,
			received.name,
			make_auto_stock_transfer=1,
			conversion_rate=80,
		)
		invoice.items[0].update(
			{"qty": 1, "price_list_rate": 100, "discount_percentage": 0, "discount_amount": 0}
		)
		invoice.save().submit()

		receipt = made_transfer(invoice)
		self.assertEqual(receipt.items[0].rate, 8000)
		entries = ledger_entries(receipt.doctype, receipt.name)
		self.assertEqual(sum(Decimal(str(row.debit)) for row in entries if row.account == stock.name), 8000)

	def test_foreign_currency_receipt_is_worth_what_its_invoice_posts(self):
		# 3 at 0.335 is 1.01, or 1.35 in the company currency; at 0.335 x 1.3333 each it would be 1.34.
		# 7 at 0.002 is 0.01, which posts 0.02 at 1.5; 0.01 x 1.5 / 7 a unit would value the receipt at 0.01.
		# Two rows of 0.01 post 0.03 at 1.5 in one total; valued on their own, each would be worth 0.02.
		# 1 at 0.004 rounds to 0, so the receipt is worth 0, not the item's standard rate.
		for rows, conversion_rate in (
			([(3, 0.335)], 1.3333),
			([(7, 0.002)], 1.5),
			([(1, 0.01), (1, 0.01)], 1.5),
			([(1, 0.004)], 1.5),
		):
			with self.subTest(rows=rows, conversion_rate=conversion_rate):
				self.assertEqual(self._received_not_billed_after_auto_receipt(rows, conversion_rate), 0)

	def test_foreign_currency_receipt_of_serial_numbers_is_worth_what_its_invoice_posts(self):
		# 100 at 1 is 123.40 at 1.234; each serial number on its own would be worth 1.23, or 123.00 in all.
		series = {"has_serial_no": 1, "serial_no_series": unique_name("FXSN")}
		self.assertEqual(self._received_not_billed_after_auto_receipt([(100, 1)], 1.234, **series), 0)

	def test_invoice_cancel_keeps_auto_receipt_once_its_stock_is_used(self):
		payable = make_account("Used Payable", root_type="Liability", account_type="Payable")
		stock = make_account("Used Stock", account_type="Stock")
		received = make_account("Used Received", root_type="Liability")
		expense = make_account("Used Expense", root_type="Expense")
		set_company_value("default_discount_account", expense.name)
		set_inventory_accounts(stock.name, received.name, expense.name)
		frappe.db.set_single_value("Books Defaults", "purchase_receipt_location", "Stores")
		item = make_item(make_account("Income", root_type="Income").name, received.name, is_stock_item=1)
		invoice = make_invoice(
			"Books Purchase Invoice",
			make_supplier(payable.name).name,
			payable.name,
			item.name,
			received.name,
			make_auto_stock_transfer=1,
		)
		invoice.submit()
		make_movement(
			"Material Issue",
			[{"item_code": item.name, "s_warehouse": "Stores", "qty": 2, "basic_rate": 10}],
		).submit()

		self.assertRaisesRegex(frappe.ValidationError, "Insufficient stock", invoice.cancel)
		self.assertEqual(stock_quantity(item.name, "Stores"), 0)

	def _check_pos_inventory(self, use_profile):
		invoice, item, location = self._make_pos_invoice(use_profile)
		invoice.submit()
		shipment = made_transfer(invoice)
		self.assertEqual(shipment.docstatus, 1)
		self.assertEqual(shipment.items[0].warehouse, location.name)
		self.assertEqual(stock_quantity(item.name, location.name), 3)
		self.assertEqual(stock_quantity(item.name, "Stores"), 0)
		invoice.cancel()
		self.assertEqual(stock_quantity(item.name, location.name), 5)

	def _make_pos_invoice(self, use_profile, opening_quantity=5):
		receivable = make_account("POS Receivable", account_type="Receivable")
		income = make_account("POS Sales", root_type="Income", account_type="Income Account")
		cogs = make_account("POS COGS", root_type="Expense", account_type="Cost of Goods Sold")
		stock = make_account("POS Stock", account_type="Stock")
		received = make_account("POS Received", root_type="Liability")
		set_company_value("default_discount_account", cogs.name)
		set_inventory_accounts(stock.name, received.name, cogs.name)
		frappe.db.set_single_value("Books Defaults", "delivery_note_location", "Stores")
		location = make_warehouse("POS Shelf")
		profile = None
		if use_profile:
			profile = frappe.get_doc(
				{
					"doctype": "Books POS Profile",
					"name": unique_name("POS Profile"),
					"warehouse": location.name,
					"allow_rate_change": 1,
					"allow_discount_change": 1,
				}
			).insert()
		frappe.db.set_single_value("Books POS Settings", "pos_profile", profile.name if profile else "")
		frappe.db.set_single_value("Books POS Settings", {"allow_rate_change": 1, "allow_discount_change": 1})
		frappe.db.set_single_value("Books POS Settings", "warehouse", "Stores" if profile else location.name)
		# The shift sells with the profile POS Settings names when it opens.
		start_pos_shift()
		party = make_customer(receivable.name)
		item = make_item(income.name, received.name, is_stock_item=1, standard_rate=10)
		make_movement(
			"Material Receipt",
			[
				{
					"item_code": item.name,
					"t_warehouse": location.name,
					"qty": opening_quantity,
					"basic_rate": 10,
				}
			],
		).submit()
		invoice = make_invoice(
			"Books Sales Invoice",
			party.name,
			receivable.name,
			item.name,
			income.name,
			is_pos=1,
		)
		return invoice, item, location

	def test_return_of_a_foreign_currency_bill_takes_the_receipt_back_at_its_rate(self):
		_received, _exchange, _receipt, bill = self._foreign_bill_of_a_receipt()
		debit_note = return_with_stock(bill)

		self.assertEqual(made_transfer(debit_note).grand_total, -365.42)

	def test_a_foreign_bill_of_a_receipt_posts_its_exchange_difference_apart(self):
		received, exchange, receipt, bill = self._foreign_bill_of_a_receipt()

		vouchers = [receipt, bill]
		self.assertEqual(balance(vouchers, received), 0)
		self.assertEqual(balance(vouchers, exchange), Decimal("-32.53"))

	def test_a_return_of_a_foreign_bill_of_a_receipt_clears_its_exchange_difference(self):
		received, exchange, _receipt, bill = self._foreign_bill_of_a_receipt()
		debit_note = return_with_stock(bill)

		vouchers = [debit_note, made_transfer(debit_note)]
		self.assertEqual(balance(vouchers, received), 0)
		self.assertEqual(balance(vouchers, exchange), Decimal("32.53"))

	def test_a_return_of_a_foreign_bill_posted_before_exchange_differences_posted_apart_clears_it(self):
		received, exchange, receipt, bill = self._foreign_bill_of_a_receipt()
		# Bills posted all of the row to stock received but not billed then.
		frappe.db.delete("Books GL Entry", {"voucher_no": bill.name, "account": exchange})
		frappe.db.set_value("Books GL Entry", {"voucher_no": bill.name, "account": received}, "debit", 332.89)
		debit_note = return_with_stock(bill)

		vouchers = [receipt, bill, debit_note, made_transfer(debit_note)]
		self.assertEqual(balance(vouchers, received), 0)
		self.assertEqual(balance(vouchers, exchange), 0)

	def _foreign_bill_of_a_receipt(self):
		"""A receipt worth 365.42 billed at an exchange rate at which the bill posts 332.89."""
		payable = make_account("FX Payable", root_type="Liability", account_type="Payable")
		received = make_account("FX Received", root_type="Liability").name
		exchange = make_account("FX Gain Loss", root_type="Expense").name
		set_company_value("exchange_gain_loss_account", exchange)
		set_inventory_accounts(
			make_account("FX Stock", account_type="Stock").name,
			received,
			make_account("FX Expense", root_type="Expense").name,
		)
		item = make_item(make_account("Income", root_type="Income").name, received, is_stock_item=1)
		receipt = frappe.get_doc(
			{
				"doctype": "Books Purchase Receipt",
				"supplier": make_supplier(payable.name, default_currency=foreign_currency()).name,
				**posting_values(now_datetime()),
				"items": [{"item_code": item.name, "warehouse": "Stores", "qty": 1, "rate": 365.42}],
			}
		).insert()
		receipt.submit()
		bill = make_receipt_invoice(receipt.name)
		bill.items[0].price_list_rate = 3.95
		bill.conversion_rate = 84.2763
		bill.insert().submit()
		return received, exchange, receipt, bill

	def _received_not_billed_after_auto_receipt(self, rows, conversion_rate, **item_values):
		"""The Stock Received But Not Billed balance a foreign currency invoice and its receipt leave."""
		payable = make_account("FX Payable", root_type="Liability", account_type="Payable")
		received = make_account("FX Received", root_type="Liability")
		set_inventory_accounts(
			make_account("FX Stock", account_type="Stock").name,
			received.name,
			make_account("FX Expense", root_type="Expense").name,
		)
		frappe.db.set_single_value("Books Defaults", "purchase_receipt_location", "Stores")
		income = make_account("Income", root_type="Income").name
		item = make_item(income, received.name, is_stock_item=1, standard_rate=10, **item_values)
		invoice = make_invoice(
			"Books Purchase Invoice",
			make_supplier(payable.name, default_currency=foreign_currency()).name,
			payable.name,
			item.name,
			received.name,
			make_auto_stock_transfer=1,
			conversion_rate=conversion_rate,
		)
		invoice.set(
			"items",
			[
				{
					"item_code": item.name,
					"qty": qty,
					"price_list_rate": price,
					"expense_account": received.name,
				}
				for qty, price in rows
			],
		)
		invoice.save().submit()
		entries = [
			*ledger_entries(invoice.doctype, invoice.name),
			*ledger_entries("Books Purchase Receipt", made_transfer(invoice).name),
		]
		return sum(
			Decimal(str(row.debit)) - Decimal(str(row.credit))
			for row in entries
			if row.account == received.name
		)


def return_with_stock(invoice):
	"""Submit a return of the whole invoice that takes its stock back too."""
	debit_note = make_purchase_return(invoice.name)
	debit_note.make_auto_stock_transfer = 1
	debit_note.insert().submit()
	return debit_note


def balance(vouchers, account):
	"""The debits less the credits the vouchers posted to the account."""
	return sum(
		Decimal(str(row.debit)) - Decimal(str(row.credit))
		for voucher in vouchers
		for row in ledger_entries(voucher.doctype, voucher.name)
		if row.account == account
	)


def made_transfer(invoice):
	"""The submitted delivery note or receipt the invoice made, which links back to it."""
	doctype = TRANSFER_DOCTYPES[invoice.doctype]
	link_field = SOURCE_LINK_FIELDS[doctype][0]
	names = frappe.get_all(f"{doctype} Item", filters={link_field: invoice.name}, pluck="parent")
	return frappe.get_doc(doctype, {"name": ["in", names], "docstatus": 1})


def save_serial_numbers(invoice, serial_numbers):
	"""Save the invoice's first row with the serial numbers, from a fresh copy as a form would."""
	invoice = frappe.get_doc(invoice.doctype, invoice.name)
	invoice.items[0].serial_no = serial_numbers
	invoice.save()
