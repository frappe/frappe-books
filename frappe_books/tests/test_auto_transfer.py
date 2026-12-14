"""Integration coverage for invoice-driven stock transfers."""

import re
from decimal import Decimal
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import now_datetime

from frappe_books.frappe_books.doctype.books_pos_opening_shift.test_books_pos_opening_shift import (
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
from frappe_books.frappe_books.doctype.books_sales_invoice.books_sales_invoice import (
	make_return as make_sales_return,
)
from frappe_books.frappe_books.doctype.books_sales_invoice.books_sales_invoice import make_shipment
from frappe_books.frappe_books.doctype.books_shipment.books_shipment import (
	make_return as make_shipment_return,
)
from frappe_books.frappe_books.doctype.books_shipment.books_shipment import (
	make_sales_invoice as make_shipment_invoice,
)
from frappe_books.frappe_books.doctype.books_stock_movement.test_books_stock_movement import (
	make_movement,
)
from frappe_books.tests.accounting import (
	foreign_currency,
	ledger_entries,
	make_account,
	make_invoice,
	make_item,
	make_number_series,
	make_party,
	post_purchase_as_before_net_rows,
	set_inventory_accounts,
	stock_quantity,
	unique_name,
)


class IntegrationTestAutoTransfer(IntegrationTestCase):
	def test_pos_shipment_uses_pos_inventory(self):
		self._check_pos_inventory(use_profile=False)

	def test_pos_shipment_uses_profile_inventory(self):
		self._check_pos_inventory(use_profile=True)

	def test_pos_shipment_still_rejects_insufficient_inventory(self):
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
			"MaterialIssue",
			[{"item": item.name, "from_location": location.name, "quantity": 5, "rate": 10}],
		).submit()

		message = f"Item {item.name} is out of stock (quantity is zero)"
		self.assertRaisesRegex(frappe.ValidationError, re.escape(message), invoice.submit)

	def test_pos_sale_without_a_location_asks_for_the_pos_inventory(self):
		invoice, _item, _location = self._make_pos_invoice(use_profile=False)
		frappe.db.set_single_value("Books Pos Settings", "inventory", None)
		frappe.db.set_single_value("Books Defaults", "shipment_location", None)

		self.assertRaisesRegex(
			frappe.ValidationError, "POS Inventory is not set. Please set it on POS Settings", invoice.submit
		)

	def test_pos_sale_preview_fills_serial_numbers_in_stock_at_the_pos(self):
		invoice, item, location = self._make_pos_invoice(use_profile=False)
		frappe.db.set_value("Books Item", item.name, "has_serial_number", 1)
		serial_numbers = sorted(unique_name("SN") for _ in range(3))
		row = {"item": item.name, "to_location": location.name, "quantity": 3, "rate": 10}
		make_movement("MaterialReceipt", [{**row, "serial_number": "\n".join(serial_numbers)}]).submit()
		invoice.items[0].quantity = 1
		invoice.items[0].serial_number = serial_numbers[0]
		invoice.append("items", {"item": item.name, "quantity": 2})

		invoice.preview()

		self.assertEqual(invoice.items[1].serial_number, "\n".join(serial_numbers[1:]))

	def test_pos_invoice_submit_rejects_serial_numbers_out_of_stock(self):
		invoice, item, _location = self._make_pos_invoice(use_profile=False)
		frappe.db.set_value("Books Item", item.name, "has_serial_number", 1)
		serial_numbers = [unique_name("SN") for _ in range(2)]
		invoice.items[0].serial_number = "\n".join(serial_numbers)
		invoice.save()

		self.assertRaisesRegex(
			frappe.ValidationError, f"{serial_numbers[0]} is not available", invoice.submit
		)

	def test_invoice_rows_follow_the_serial_number_rules(self):
		invoice, item = self._sales_invoice()
		frappe.db.set_value("Books Item", item, "has_serial_number", 1)
		shipped, kept, other = (unique_name("SN") for _ in range(3))
		row = {"item": item, "to_location": "Stores", "quantity": 3, "rate": 10}
		make_movement("MaterialReceipt", [{**row, "serial_number": f"{shipped}\n{kept}\n{other}"}]).submit()
		make_movement(
			"MaterialIssue",
			[{"item": item, "from_location": "Stores", "quantity": 1, "rate": 10, "serial_number": shipped}],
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

		frappe.db.set_value("Books Item", plain_item, "has_serial_number", 1)
		self.assertRaisesRegex(
			frappe.ValidationError,
			"belongs to another item",
			save_serial_numbers,
			plain_invoice,
			f"{kept}\n{other}",
		)
		save_serial_numbers(invoice, f"{kept}\n{other}")
		# Serial numbers not yet received pass: a sale may be invoiced before its stock arrives.
		save_serial_numbers(invoice, f"{unique_name('SN')}\n{unique_name('SN')}")

	def test_sales_invoice_creates_and_cancels_shipment(self):
		invoice, item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.submit()

		shipment = frappe.get_doc("Books Shipment", invoice.reload().back_reference)
		self.assertEqual(shipment.docstatus, 1)
		self.assertEqual(shipment.back_reference, invoice.name)
		self.assertEqual(stock_quantity(item, "Stores"), 3)
		self.assertEqual([invoice.stock_not_transferred, invoice.items[0].stock_not_transferred], [0, 0])

		invoice.cancel()
		self.assertEqual(frappe.db.get_value("Books Shipment", shipment.name, "docstatus"), 2)
		self.assertEqual(stock_quantity(item, "Stores"), 5)

	def test_invoice_cancel_takes_back_what_it_shipped_beside_the_shipment_it_bills(self):
		_draft, billed_item = self._sales_invoice()
		invoice, item = self._sales_invoice()
		shipment = frappe.get_doc(
			{
				"doctype": "Books Shipment",
				"party": invoice.party,
				"date": invoice.date,
				"items": [{"item": billed_item, "location": "Stores", "quantity": 2, "rate": 10}],
			}
		).insert()
		shipment.submit()
		billing = make_shipment_invoice(shipment.name)
		billing.append("items", {"item": item, "quantity": 1, "rate": 10})
		billing.update({"make_auto_stock_transfer": 1, "make_auto_payment": 0})
		billing.insert().submit()
		self.assertEqual(stock_quantity(item, "Stores"), 4)

		billing.cancel()

		self.assertEqual(stock_quantity(item, "Stores"), 5)
		self.assertEqual(frappe.db.get_value("Books Shipment", shipment.name, "docstatus"), 1)

	def test_a_zero_value_invoice_posts_no_ledger_entries_and_still_moves_stock(self):
		for make, transfer_doctype in (
			(self._sales_invoice, "Books Shipment"),
			(self._purchase_invoice, "Books Purchase Receipt"),
		):
			with self.subTest(make=make.__name__):
				invoice, _item = make(make_auto_stock_transfer=1)
				invoice.items[0].update({"rate": 0, "is_manual_rate": 1, "item_discount_percent": 0})
				invoice.save().submit()

				self.assertEqual(ledger_entries(invoice.doctype, invoice.name), [])
				self.assertEqual(invoice.db_get("status"), "Paid")
				transfer = invoice.reload().back_reference
				self.assertEqual(frappe.db.get_value(transfer_doctype, transfer, "docstatus"), 1)

	def test_a_duplicate_shipment_is_not_linked_to_the_invoice(self):
		invoice, _item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.submit()

		shipment = frappe.get_doc("Books Shipment", invoice.reload().back_reference)
		# /books copies a document without the fields its DocType marks no_copy.
		duplicate = frappe.copy_doc(shipment, ignore_no_copy=False)

		self.assertIsNone(duplicate.back_reference)
		self.assertEqual(duplicate.items[0].quantity, 2)

	def test_invoice_submit_stores_its_own_quantity_to_transfer(self):
		invoice, _item = self._sales_invoice()
		invoice.stock_not_transferred = 0
		invoice.items[0].stock_not_transferred = 0
		invoice.save().submit()

		self.assertEqual([invoice.stock_not_transferred, invoice.items[0].stock_not_transferred], [2, 2])
		invoice.reload()
		self.assertEqual([invoice.stock_not_transferred, invoice.items[0].stock_not_transferred], [2, 2])

	def test_invoice_rows_follow_the_item_batch_rule(self):
		invoice, item = self._sales_invoice()
		frappe.db.set_value("Books Item", item, "has_batch", 1)

		self.assertRaisesRegex(frappe.ValidationError, "Please select a batch first", invoice.save)

	def test_return_without_original_transfer_does_not_ship_again(self):
		original, item = self._sales_invoice()
		original.submit()
		return_invoice = frappe.get_doc(
			{
				"doctype": original.doctype,
				"party": original.party,
				"account": original.account,
				"date": original.date,
				"return_against": original.name,
				"make_auto_stock_transfer": 1,
				"items": [{"item": item, "rate": 100, "quantity": -2, "item_discount_percent": 10}],
			}
		).insert()

		self.assertRaisesRegex(frappe.ValidationError, "no stock transfer to return", return_invoice.submit)
		self.assertEqual(stock_quantity(item, "Stores"), 5)

	def test_invoice_cancel_keeps_a_shipment_that_has_a_return(self):
		invoice, _item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.submit()
		shipment = frappe.get_doc("Books Shipment", invoice.reload().back_reference)
		return_shipment = frappe.get_doc(
			{
				"doctype": shipment.doctype,
				"party": shipment.party,
				"date": shipment.date,
				"return_against": shipment.name,
				"items": [{**shipment.items[0].as_dict(no_default_fields=True), "quantity": -1}],
			}
		)
		return_shipment.insert().submit()

		self.assertRaises(frappe.LinkExistsError, invoice.cancel)

	def test_shipment_takes_the_invoice_rate_net_of_its_discount_in_the_company_currency(self):
		invoice, _item = self._sales_invoice(currency=foreign_currency(), exchange_rate=1.2345)
		round_off = make_account("Auto Round Off", root_type="Expense").name
		frappe.db.set_single_value("Books Accounting Settings", "round_off_account", round_off)
		invoice.items[0].update({"set_item_discount_amount": 1, "item_discount_amount": 10})
		invoice.save().submit()

		# 2 x 100 less 10 is 190, or 234.56 in the company currency.
		row = make_shipment(invoice.name).items[0]
		self.assertEqual(
			(row.rate, row.amount, row.item_discount_amount), (Decimal("117.28"), Decimal("234.56"), None)
		)

	def test_auto_transfer_requires_a_default_location(self):
		invoice, _item = self._sales_invoice(make_auto_stock_transfer=1)
		frappe.db.set_single_value("Books Defaults", "shipment_location", None)

		self.assertRaisesRegex(frappe.ValidationError, "Set Shipment Location", invoice.submit)

	def test_shipment_maps_only_what_the_invoice_has_not_shipped(self):
		invoice, item = self._sales_invoice(currency=foreign_currency(), exchange_rate=2)
		invoice.submit()
		first = make_shipment(invoice.name)
		first.items[0].update({"quantity": 1, "transfer_quantity": 1})
		first.insert().submit()

		shipment = make_shipment(invoice.name)

		self.assertEqual((shipment.back_reference, shipment.return_against), (invoice.name, None))
		self.assertEqual(
			[(row.item, row.quantity, row.rate, row.location) for row in shipment.items],
			# 100 less 10% at 2 to the company currency.
			[(item, 1, 180, "Stores")],
		)
		shipment.insert().submit()
		self.assertRaisesRegex(frappe.ValidationError, "no stock left", make_shipment, invoice.name)

	def test_shipment_uses_the_defaults_series(self):
		series = make_number_series("Shipment")
		frappe.db.set_single_value("Books Defaults", "shipment_number_series", series)
		invoice, _item = self._sales_invoice()
		invoice.submit()

		shipment = make_shipment(invoice.name)

		self.assertIsNone(shipment.number_series)
		self.assertTrue(shipment.insert().name.startswith(series), shipment.name)

	def test_receipt_of_a_return_returns_against_the_original_receipt(self):
		invoice, _item = self._purchase_invoice(make_auto_stock_transfer=1)
		invoice.submit()
		purchase_return = make_purchase_return(invoice.name)
		purchase_return.make_auto_stock_transfer = 0
		purchase_return.insert().submit()

		receipt = make_purchase_receipt(purchase_return.name)

		self.assertEqual(receipt.return_against, invoice.reload().back_reference)
		self.assertEqual([row.quantity for row in receipt.items], [-2])

	def test_return_shipment_reverses_the_shipment_made_by_hand(self):
		invoice, _item = self._sales_invoice()
		invoice.submit()
		shipment = make_shipment(invoice.name).insert()
		shipment.submit()
		credit_note = make_sales_return(invoice.name)
		credit_note.insert().submit()

		self.assertEqual(make_shipment(credit_note.name).return_against, shipment.name)

	def test_return_takes_stock_back_to_each_shipment_that_shipped_it(self):
		invoice, item = self._sales_invoice()
		shipments = self._ship_one_at_a_time(invoice)
		credit_note = make_sales_return(invoice.name)
		credit_note.make_auto_stock_transfer = 1
		credit_note.insert().submit()

		returned = frappe.get_all(
			"Books Shipment",
			filters={"return_against": ["in", shipments], "docstatus": 1},
			pluck="return_against",
		)
		self.assertEqual(sorted(returned), sorted(shipments))
		self.assertEqual(stock_quantity(item, "Stores"), 5)
		credit_note.cancel()
		self.assertEqual(stock_quantity(item, "Stores"), 3)

	def test_shipment_of_a_return_takes_back_one_shipment_at_a_time(self):
		invoice, _item = self._sales_invoice()
		shipments = self._ship_one_at_a_time(invoice)
		credit_note = make_sales_return(invoice.name)
		credit_note.insert().submit()

		for shipment in shipments:
			returned = make_shipment(credit_note.name)
			self.assertEqual(
				(returned.return_against, [row.quantity for row in returned.items]), (shipment, [-1])
			)
			returned.insert().submit()

	def test_return_takes_back_the_serial_numbers_its_shipment_picked(self):
		invoice, item = self._sales_invoice(make_auto_stock_transfer=1)
		frappe.db.set_value("Books Item", item, "has_serial_number", 1)
		serials = "\n".join(unique_name("SN") for _ in range(2))
		row = {"item": item, "to_location": "Stores", "quantity": 2, "rate": 10, "serial_number": serials}
		make_movement("MaterialReceipt", [row]).submit()
		# The sale ships after the serial numbers arrive.
		invoice.update({"date": now_datetime()}).save().submit()
		shipped = made_transfer(invoice).items[0].serial_number.splitlines()

		first = make_sales_return(invoice.name)
		first.items[0].update({"quantity": -1, "transfer_quantity": -1})
		first.insert().submit()
		self.assertEqual(made_transfer(first).items[0].serial_number, shipped[0])

		second = make_sales_return(invoice.name)
		second.items[0].serial_number = unique_name("SN")
		self.assertRaisesRegex(frappe.ValidationError, "is not in", second.insert)
		second.items[0].serial_number = shipped[1]
		second.insert().submit()
		self.assertEqual(made_transfer(second).items[0].serial_number, shipped[1])

	def test_purchase_return_takes_back_the_serial_numbers_its_receipt_made(self):
		invoice, item = self._purchase_invoice(make_auto_stock_transfer=1)
		frappe.db.set_value(
			"Books Item", item, {"has_serial_number": 1, "serial_number_series": unique_name("PSN")}
		)
		invoice.submit()
		received = made_transfer(invoice).items[0].serial_number.splitlines()

		purchase_return = make_purchase_return(invoice.name)
		purchase_return.items[0].update({"quantity": -1, "transfer_quantity": -1})
		purchase_return.insert().submit()

		self.assertEqual(made_transfer(purchase_return).items[0].serial_number, received[0])

	def test_return_shipment_links_each_row_to_the_shipment_row_it_takes_back(self):
		invoice, item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.items[0].quantity = 1
		invoice.append("items", {"item": item, "account": invoice.items[0].account, "rate": 8, "quantity": 1})
		invoice.save().submit()
		shipment = made_transfer(invoice)
		credit_note = make_sales_return(invoice.name)
		credit_note.insert().submit()

		returned = made_transfer(credit_note)

		self.assertEqual(
			[row.return_against_row for row in returned.items], [row.name for row in shipment.items]
		)
		self.assertRaisesRegex(frappe.ValidationError, "fully returned", make_shipment_return, shipment.name)

	def test_invoice_cancel_names_its_return_before_the_return_shipment(self):
		invoice, _item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.submit()
		credit_note = make_sales_return(invoice.name).insert()
		credit_note.submit()

		self.assertRaisesRegex(
			frappe.LinkExistsError,
			f"Cancel the returns of {invoice.name} first: {credit_note.name}",
			invoice.cancel,
		)

	def test_invoice_cancel_names_the_shipment_made_from_it_to_cancel_first(self):
		invoice, _item = self._sales_invoice()
		invoice.submit()
		shipment = make_shipment(invoice.name).insert()
		shipment.submit()

		self.assertRaisesRegex(
			frappe.LinkExistsError,
			f"Cancel the stock transfers of {invoice.name} first: {shipment.name}",
			invoice.cancel,
		)

	def test_a_return_reads_the_returns_before_it_with_locking_reads(self):
		invoice, _item = self._sales_invoice()
		invoice.submit()
		shipment = make_shipment(invoice.name).insert()
		shipment.submit()
		shipment_return = make_shipment_return(shipment.name)
		shipment_return.items[0].update({"quantity": -1, "transfer_quantity": -1})
		shipment_return.insert()

		with patch.object(frappe.db, "get_values", wraps=frappe.db.get_values) as get_values:
			shipment_return.submit()

		reads = [call for call in get_values.call_args_list if "return_against" in str(call.args[1])]
		self.assertTrue(reads)
		self.assertTrue(all(call.kwargs.get("for_update") for call in reads))

	def test_shipment_made_from_an_invoice_ships_to_its_customer(self):
		invoice, _item = self._sales_invoice()
		invoice.submit()
		shipment = make_shipment(invoice.name)
		shipment.party = make_party(make_account("Other Receivable", account_type="Receivable").name).name

		self.assertRaisesRegex(frappe.ValidationError, "must use its party", shipment.insert().submit)

	def test_return_takes_stock_back_to_the_location_it_left(self):
		invoice, item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.submit()
		other = (
			frappe.get_doc({"doctype": "Books Location", "name": unique_name("Other Shelf")}).insert().name
		)
		frappe.db.set_single_value("Books Defaults", "shipment_location", other)

		credit_note = make_sales_return(invoice.name)
		credit_note.make_auto_stock_transfer = 1
		credit_note.insert().submit()

		self.assertEqual(stock_quantity(item, "Stores"), 5)
		self.assertEqual(stock_quantity(item, other), 0)

	def test_return_needs_no_default_location_for_the_stock_it_takes_back(self):
		invoice, item = self._sales_invoice(make_auto_stock_transfer=1)
		invoice.submit()
		frappe.db.set_single_value("Books Defaults", "shipment_location", None)

		credit_note = make_sales_return(invoice.name)
		credit_note.make_auto_stock_transfer = 1
		credit_note.insert().submit()

		self.assertEqual(stock_quantity(item, "Stores"), 5)

	def _ship_one_at_a_time(self, invoice):
		"""Submit the invoice and ship each unit of its two on its own shipment."""
		invoice.submit()
		shipments = []
		for _ in range(2):
			shipment = make_shipment(invoice.name)
			shipment.items[0].update({"quantity": 1, "transfer_quantity": 1})
			shipment.insert().submit()
			shipments.append(shipment.name)
		return shipments

	def _purchase_invoice(self, **values):
		# Inventory is on in tests, so a test asks for the automatic transfer it wants.
		values.setdefault("make_auto_stock_transfer", 0)
		payable = make_account("Map Payable", root_type="Liability", account_type="Payable")
		stock = make_account("Map Stock", account_type="Stock")
		received = make_account("Map Received", root_type="Liability")
		expense = make_account("Map Expense", root_type="Expense")
		frappe.db.set_single_value("Books Accounting Settings", "discount_account", expense.name)
		set_inventory_accounts(stock.name, received.name, expense.name)
		frappe.db.set_single_value("Books Defaults", "purchase_receipt_location", "Stores")
		item = make_item(make_account("Income", root_type="Income").name, received.name, track_item=1)
		invoice = make_invoice(
			"Books Purchase Invoice",
			make_party(payable.name, role="Supplier").name,
			payable.name,
			item.name,
			received.name,
			**values,
		)
		return invoice, item.name

	def _sales_invoice(self, currency=None, **values):
		# Inventory is on in tests, so a test asks for the automatic transfer it wants.
		values.setdefault("make_auto_stock_transfer", 0)
		receivable = make_account("Auto Receivable", account_type="Receivable")
		income = make_account("Auto Sales", root_type="Income", account_type="Income Account")
		cogs = make_account("Auto COGS", root_type="Expense", account_type="Cost of Goods Sold")
		stock = make_account("Auto Stock", account_type="Stock")
		received = make_account("Auto Received", root_type="Liability")
		frappe.db.set_single_value("Books Accounting Settings", "discount_account", cogs.name)
		set_inventory_accounts(stock.name, received.name, cogs.name)
		frappe.db.set_single_value("Books Defaults", "shipment_location", "Stores")
		item = make_item(income.name, received.name, track_item=1, rate=10)
		make_movement(
			"MaterialReceipt",
			[{"item": item.name, "to_location": "Stores", "quantity": 5, "rate": 10}],
		).submit()
		invoice = make_invoice(
			"Books Sales Invoice",
			make_party(receivable.name, currency=currency).name,
			receivable.name,
			item.name,
			income.name,
			**values,
		)
		return invoice, item.name

	def test_a_discounted_purchase_and_its_receipt_clear_stock_received_but_not_billed(self):
		# 2 x 100 less 10%: the receipt is worth what the invoice posts for its row, 180, or 200 when the
		# discount comes after tax and posts on its own.
		for discount_after_tax, value in ((0, 90), (1, 100)):
			with self.subTest(discount_after_tax=discount_after_tax):
				invoice, _item = self._purchase_invoice(
					make_auto_stock_transfer=1, discount_after_tax=discount_after_tax
				)
				invoice.submit()
				receipt = made_transfer(invoice)
				received = invoice.items[0].account
				entries = [
					*ledger_entries(invoice.doctype, invoice.name),
					*ledger_entries(receipt.doctype, receipt.name),
				]
				balance = sum(
					Decimal(str(row.debit)) - Decimal(str(row.credit))
					for row in entries
					if row.account == received
				)

				self.assertEqual(balance, 0)
				self.assertEqual(receipt.items[0].rate, value)

	def test_foreign_currency_receipt_uses_base_currency_rate(self):
		payable = make_account("FX Payable", root_type="Liability", account_type="Payable")
		stock = make_account("FX Stock", account_type="Stock")
		received = make_account("FX Received", root_type="Liability")
		expense = make_account("FX Expense", root_type="Expense")
		set_inventory_accounts(stock.name, received.name, expense.name)
		frappe.db.set_single_value("Books Defaults", "purchase_receipt_location", "Stores")
		item = make_item(make_account("Income", root_type="Income").name, received.name, track_item=1)
		invoice = make_invoice(
			"Books Purchase Invoice",
			make_party(payable.name, role="Supplier", currency=foreign_currency()).name,
			payable.name,
			item.name,
			received.name,
			make_auto_stock_transfer=1,
			exchange_rate=80,
		)
		invoice.items[0].update({"quantity": 1, "rate": 100, "item_discount_percent": 0})
		invoice.save().submit()

		receipt = frappe.get_doc("Books Purchase Receipt", invoice.reload().back_reference)
		self.assertEqual(receipt.items[0].rate, 8000)
		entries = ledger_entries(receipt.doctype, receipt.name)
		self.assertEqual(sum(Decimal(str(row.debit)) for row in entries if row.account == stock.name), 8000)

	def test_foreign_currency_receipt_is_worth_what_its_invoice_posts(self):
		# 3 at 0.335 is 1.01, or 1.35 in the company currency; at 0.335 x 1.3333 each it would be 1.34.
		# 7 at 0.002 is 0.01, which posts 0.02 at 1.5; 0.01 x 1.5 / 7 a unit would value the receipt at 0.01.
		# Two rows of 0.01 post 0.03 at 1.5 in one total; valued on their own, each would be worth 0.02.
		# 1 at 0.004 rounds to 0, so the receipt is worth 0, not the item's standard rate.
		for rows, exchange_rate in (
			([(3, 0.335)], 1.3333),
			([(7, 0.002)], 1.5),
			([(1, 0.01), (1, 0.01)], 1.5),
			([(1, 0.004)], 1.5),
		):
			with self.subTest(rows=rows, exchange_rate=exchange_rate):
				self.assertEqual(self._received_not_billed_after_auto_receipt(rows, exchange_rate), 0)

	def _received_not_billed_after_auto_receipt(self, rows, exchange_rate, **item_values):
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
		item = make_item(income, received.name, track_item=1, rate=10, **item_values)
		invoice = make_invoice(
			"Books Purchase Invoice",
			make_party(payable.name, role="Supplier", currency=foreign_currency()).name,
			payable.name,
			item.name,
			received.name,
			make_auto_stock_transfer=1,
			exchange_rate=exchange_rate,
		)
		invoice.set(
			"items",
			[
				{"item": item.name, "quantity": quantity, "rate": rate, "account": received.name}
				for quantity, rate in rows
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

	def test_foreign_currency_receipt_of_serial_numbers_is_worth_what_its_invoice_posts(self):
		# 100 at 1 is 123.40 at 1.234; each serial number on its own would be worth 1.23, or 123.00 in all.
		series = {"has_serial_number": 1, "serial_number_series": unique_name("FXSN")}
		self.assertEqual(self._received_not_billed_after_auto_receipt([(100, 1)], 1.234, **series), 0)

	def test_return_of_a_foreign_currency_bill_takes_the_receipt_back_at_its_rate(self):
		# The bill posts 332.89 at its exchange rate; the receipt is worth 365.42.
		payable = make_account("FX Payable", root_type="Liability", account_type="Payable")
		received = make_account("FX Received", root_type="Liability")
		set_inventory_accounts(
			make_account("FX Stock", account_type="Stock").name,
			received.name,
			make_account("FX Expense", root_type="Expense").name,
		)
		item = make_item(make_account("Income", root_type="Income").name, received.name, track_item=1)
		supplier = make_party(payable.name, role="Supplier", currency=foreign_currency()).name
		receipt = frappe.get_doc(
			{
				"doctype": "Books Purchase Receipt",
				"party": supplier,
				"date": now_datetime(),
				"items": [{"item": item.name, "location": "Stores", "quantity": 1, "rate": 365.42}],
			}
		).insert()
		receipt.submit()
		bill = make_receipt_invoice(receipt.name)
		bill.exchange_rate = 84.2763
		bill.insert().submit()

		credit_note = make_purchase_return(bill.name)
		credit_note.make_auto_stock_transfer = 1
		credit_note.insert().submit()

		self.assertEqual(made_transfer(credit_note).grand_total, -365.42)

	def test_a_receipt_of_a_bill_posted_before_rows_posted_net_clears_stock_received_but_not_billed(self):
		invoice, _item = self._purchase_invoice()
		invoice.submit()
		post_purchase_as_before_net_rows(invoice)

		receipt = make_purchase_receipt(invoice.name).insert().submit()

		# The bill posted its row's 200 and its discount of 20 on its own, so the receipt is worth 200.
		received = invoice.items[0].account
		entries = [
			*ledger_entries(invoice.doctype, invoice.name),
			*ledger_entries(receipt.doctype, receipt.name),
		]
		balance = sum(
			Decimal(str(row.debit)) - Decimal(str(row.credit)) for row in entries if row.account == received
		)
		self.assertEqual((receipt.grand_total, balance), (200, 0))

	def test_return_of_a_bill_of_a_discounted_receipt_shows_the_receipt_net_rate(self):
		payable = make_account("Map Payable", root_type="Liability", account_type="Payable")
		received = make_account("Map Received", root_type="Liability")
		set_inventory_accounts(
			make_account("Map Stock", account_type="Stock").name,
			received.name,
			make_account("Map Expense", root_type="Expense").name,
		)
		item = make_item(make_account("Income", root_type="Income").name, received.name, track_item=1)
		supplier = make_party(payable.name, role="Supplier").name
		receipt = frappe.get_doc(
			{
				"doctype": "Books Purchase Receipt",
				"party": supplier,
				"date": now_datetime(),
				"items": [
					{
						"item": item.name,
						"location": "Stores",
						"quantity": 2,
						"rate": 100,
						"item_discount_percent": 10,
					}
				],
			}
		).insert()
		receipt.submit()
		bill = make_receipt_invoice(receipt.name).insert().submit()

		credit_note = make_purchase_return(bill.name)
		credit_note.make_auto_stock_transfer = 1
		credit_note.insert().submit()

		# 2 at 100 less 10% is 180, which the return takes back.
		self.assertEqual(made_transfer(credit_note).grand_total, -180)

	def test_invoice_cancel_keeps_auto_receipt_once_its_stock_is_used(self):
		payable = make_account("Used Payable", root_type="Liability", account_type="Payable")
		stock = make_account("Used Stock", account_type="Stock")
		received = make_account("Used Received", root_type="Liability")
		expense = make_account("Used Expense", root_type="Expense")
		frappe.db.set_single_value("Books Accounting Settings", "discount_account", expense.name)
		set_inventory_accounts(stock.name, received.name, expense.name)
		frappe.db.set_single_value("Books Defaults", "purchase_receipt_location", "Stores")
		item = make_item(make_account("Income", root_type="Income").name, received.name, track_item=1)
		invoice = make_invoice(
			"Books Purchase Invoice",
			make_party(payable.name, role="Supplier").name,
			payable.name,
			item.name,
			received.name,
			make_auto_stock_transfer=1,
		)
		invoice.submit()
		make_movement(
			"MaterialIssue",
			[{"item": item.name, "from_location": "Stores", "quantity": 2, "rate": 10}],
		).submit()

		self.assertRaisesRegex(frappe.ValidationError, "Insufficient stock", invoice.cancel)
		self.assertEqual(stock_quantity(item.name, "Stores"), 0)

	def _check_pos_inventory(self, use_profile):
		invoice, item, location = self._make_pos_invoice(use_profile)
		invoice.submit()
		shipment = frappe.get_doc("Books Shipment", invoice.reload().back_reference)
		self.assertEqual(shipment.docstatus, 1)
		self.assertEqual(shipment.items[0].location, location.name)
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
		frappe.db.set_single_value("Books Accounting Settings", "discount_account", cogs.name)
		set_inventory_accounts(stock.name, received.name, cogs.name)
		frappe.db.set_single_value("Books Defaults", "shipment_location", "Stores")
		location = frappe.get_doc({"doctype": "Books Location", "name": unique_name("POS Shelf")}).insert()
		profile = None
		if use_profile:
			profile = frappe.get_doc(
				{
					"doctype": "Books Pos Profile",
					"name": unique_name("POS Profile"),
					"inventory": location.name,
					"can_change_rate": 1,
					"can_edit_discount": 1,
				}
			).insert()
		frappe.db.set_single_value("Books Pos Settings", "pos_profile", profile.name if profile else "")
		frappe.db.set_single_value("Books Pos Settings", {"can_change_rate": 1, "can_edit_discount": 1})
		frappe.db.set_single_value("Books Pos Settings", "inventory", "Stores" if profile else location.name)
		# The shift sells with the profile POS Settings names when it opens.
		start_pos_shift()
		party = make_party(receivable.name)
		item = make_item(income.name, received.name, track_item=1, rate=10)
		make_movement(
			"MaterialReceipt",
			[{"item": item.name, "to_location": location.name, "quantity": opening_quantity, "rate": 10}],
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


def made_transfer(invoice):
	"""The submitted shipment or purchase receipt the invoice made, which links back to it."""
	doctype = frappe.get_meta(invoice.doctype).get_field("back_reference").options
	return frappe.get_doc(doctype, {"back_reference": invoice.name, "docstatus": 1})


def save_serial_numbers(invoice, serial_numbers):
	"""Save the invoice's first row with the serial numbers, from a fresh copy as a form would."""
	invoice = frappe.get_doc(invoice.doctype, invoice.name)
	invoice.items[0].serial_number = serial_numbers
	invoice.save()
