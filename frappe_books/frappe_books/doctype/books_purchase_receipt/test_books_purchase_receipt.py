# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from frappe_books.frappe_books.doctype.books_purchase_receipt.books_purchase_receipt import (
	make_purchase_invoice,
	make_return,
)
from frappe_books.patches import link_stock_ledger_entries_to_rows
from frappe_books.tests.accounting import (
	ledger_entries,
	make_account,
	make_item,
	make_party,
	set_inventory_accounts,
	stock_quantity,
	unique_name,
)
from frappe_books.tests.test_stock_location import make_location
from frappe_books.tests.test_units import make_uom


class IntegrationTestBooksPurchaseReceipt(IntegrationTestCase):
	def test_receipt_adds_stock_and_posts_inventory_accounts(self):
		stock = make_account("Stock", account_type="Stock")
		received = make_account(
			"Received Not Billed", root_type="Liability", account_type="Stock Received But Not Billed"
		)
		cogs = make_account("COGS", root_type="Expense", account_type="Cost of Goods Sold")
		income = make_account("Income", root_type="Income")
		payable = make_account("Payable", root_type="Liability", account_type="Payable")
		party = make_party(payable.name, role="Supplier")
		item = make_item(income.name, received.name, track_item=1)
		set_inventory_accounts(stock.name, received.name, cogs.name)

		receipt = frappe.get_doc(
			{
				"doctype": "Books Purchase Receipt",
				"party": party.name,
				"date": now_datetime(),
				"items": [{"item": item.name, "location": "Stores", "quantity": 4, "rate": 25}],
			}
		).insert()
		receipt.submit()

		self.assertEqual(stock_quantity(item.name, "Stores"), 4)
		entries = ledger_entries(receipt.doctype, receipt.name)
		self.assertEqual(sum(Decimal(str(row.debit or 0)) for row in entries), Decimal("100"))
		self.assertEqual(sum(Decimal(str(row.credit or 0)) for row in entries), Decimal("100"))

	def test_purchase_return_posts_the_cost_it_was_received_at(self):
		stock = make_account("Stock", account_type="Stock")
		received = make_account(
			"Received", root_type="Liability", account_type="Stock Received But Not Billed"
		)
		cogs = make_account("COGS", root_type="Expense", account_type="Cost of Goods Sold")
		set_inventory_accounts(stock.name, received.name, cogs.name)
		item = make_item(
			make_account("Income", root_type="Income").name,
			make_account("Received", root_type="Liability").name,
			track_item=1,
		)
		make_receipt(item.name, quantity=2, rate=10)
		receipt = make_receipt(item.name, quantity=2, rate=20)

		purchase_return = make_receipt(item.name, quantity=-1, rate=20, return_against=receipt.name)

		entries = ledger_entries(purchase_return.doctype, purchase_return.name)
		stock_credit = sum(Decimal(str(row.credit or 0)) for row in entries if row.account == stock.name)
		self.assertEqual(stock_credit, Decimal("20"))
		self.assertEqual(stock_value_change(purchase_return), -stock_credit)

		# A restatement keeps the return at its receipt's cost.
		make_receipt(item.name, quantity=1, rate=5, date=add_to_date(now_datetime(), hours=-1))
		self.assertEqual(stock_value_change(purchase_return), Decimal("-20"))

	def test_purchase_return_of_stock_already_used_takes_the_oldest_stock(self):
		item = self._tracked_item()
		now = now_datetime()
		receipt = make_receipt(item, quantity=1, rate=100, date=add_to_date(now, hours=-3))
		move_stock(item, "MaterialIssue", 1, add_to_date(now, hours=-2), from_location="Stores")
		move_stock(item, "MaterialReceipt", 2, add_to_date(now, hours=-1), to_location="Stores", rate=1)

		purchase_return = make_receipt(item, quantity=-1, rate=100, return_against=receipt.name)

		# No stock is left at 100, so the return takes stock at 1, as ERPNext does, and none goes below zero.
		self.assertEqual(stock_value_change(purchase_return), Decimal("-1"))
		self.assertEqual(stock_value(item), Decimal("1"))

	def test_purchase_return_takes_the_stock_at_its_receipt_rate_not_its_rounded_value(self):
		item = self._tracked_item()
		now = now_datetime()
		move_stock(item, "MaterialReceipt", 3, add_to_date(now, hours=-2), to_location="Stores", rate=5)
		# 3 at 0.333 is worth 1.00, or 0.3333 each.
		receipt = make_receipt(item, quantity=3, rate="0.333", date=add_to_date(now, hours=-1))

		purchase_return = make_receipt(item, quantity=-1, rate="0.333", return_against=receipt.name)

		self.assertEqual(stock_value_change(purchase_return), Decimal("-0.33"))

	def test_a_discounted_receipt_is_returned_at_its_net_rate(self):
		item = self._tracked_item()
		now = now_datetime()
		move_stock(item, "MaterialReceipt", 1, add_to_date(now, hours=-2), to_location="Stores", rate=50)
		# 3 at 100 less 10 is 290, or 96.666666667 each.
		receipt = make_receipt(
			item, quantity=3, rate=100, item_discount_amount=10, date=add_to_date(now, hours=-1)
		)

		purchase_return = make_return(receipt.name)
		purchase_return.items[0].quantity = -1
		purchase_return.insert().submit()

		self.assertEqual(purchase_return.items[0].rate, Decimal("96.666666667"))
		self.assertEqual(
			(purchase_return.grand_total, stock_value_change(purchase_return)),
			(Decimal("-96.67"), Decimal("-96.67")),
		)

	def test_a_part_of_a_receipt_with_a_fixed_discount_is_returned_at_its_net_rate(self):
		item = self._tracked_item()
		# 2 at 100 less 150 is 50, or 25 each.
		receipt = make_receipt(item, quantity=2, rate=100, item_discount_amount=150)

		purchase_return = make_return(receipt.name)
		purchase_return.items[0].quantity = -1
		purchase_return.insert().submit()

		self.assertEqual(
			(purchase_return.grand_total, stock_value_change(purchase_return)),
			(Decimal("-25"), Decimal("-25")),
		)

	def test_a_bill_of_a_receipt_valued_before_its_discount_clears_stock_received_but_not_billed(self):
		received = make_account("Received", root_type="Liability")
		stock = make_account("Stock", account_type="Stock")
		set_inventory_accounts(stock.name, received.name, make_account("COGS", root_type="Expense").name)
		discount = make_account("Discount", root_type="Expense").name
		frappe.db.set_single_value("Books Accounting Settings", "discount_account", discount)
		item = make_item(make_account("Income", root_type="Income").name, received.name, track_item=1)
		receipt = make_receipt(item.name, quantity=2, rate=100, item_discount_percent=10)
		# Receipts were worth their rows before their discounts, before rows were worth their net amount.
		receipt.items[0].db_set("amount", 200)
		for entry in ledger_entries(receipt.doctype, receipt.name):
			side = "debit" if entry.debit else "credit"
			frappe.db.set_value(
				"Books Ledger Entry", {"voucher_no": receipt.name, "account": entry.account}, side, 200
			)

		bill = make_purchase_invoice(receipt.name).insert().submit()

		entries = [*ledger_entries(receipt.doctype, receipt.name), *ledger_entries(bill.doctype, bill.name)]
		balance = sum(
			Decimal(str(row.debit)) - Decimal(str(row.credit))
			for row in entries
			if row.account == received.name
		)
		self.assertEqual(balance, 0)

	def test_a_return_of_a_fully_discounted_row_keeps_its_zero_rate(self):
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			make_account("Received", root_type="Liability").name,
			make_account("COGS", root_type="Expense").name,
		)
		income = make_account("Income", root_type="Income").name
		item = make_item(income, make_account("Received", root_type="Liability").name, track_item=1, rate=125)
		receipt = make_receipt(item.name, quantity=1, rate=100, item_discount_percent=100)

		purchase_return = make_return(receipt.name).insert()

		self.assertEqual((purchase_return.items[0].rate, purchase_return.grand_total), (0, 0))

	def test_a_fully_discounted_receipt_brings_its_stock_in_at_zero(self):
		item = self._tracked_item()

		receipt = make_receipt(item, quantity=1, rate="0.015", item_discount_percent=100)

		self.assertEqual((receipt.grand_total, stock_value_change(receipt)), (0, 0))

	def test_purchase_return_of_free_stock_sends_it_back_at_zero(self):
		item = self._tracked_item()
		now = now_datetime()
		move_stock(item, "MaterialReceipt", 1, add_to_date(now, hours=-3), to_location="Stores", rate=100)
		receipt = make_receipt(item, quantity=1, rate=0, date=add_to_date(now, hours=-1))

		purchase_return = make_receipt(item, quantity=-1, rate=0, return_against=receipt.name)

		# The free unit goes back at zero, not at the 100 of the older unit, also once a repost restates it.
		self.assertEqual(stock_value_change(purchase_return), 0)
		move_stock(item, "MaterialReceipt", 1, add_to_date(now, hours=-2), to_location="Stores", rate=50)
		self.assertEqual(stock_value_change(purchase_return), 0)
		self.assertEqual(stock_value(item), Decimal("150"))

	def test_purchase_return_row_takes_back_stock_at_its_own_receipt_rows_rate(self):
		item = self._tracked_item()
		now = now_datetime()
		make_receipt(item, quantity=10, rate=1, date=add_to_date(now, hours=-2))
		row = {"item": item, "location": "Stores", "quantity": 10}
		receipt = self._receipt(add_to_date(now, hours=-1), [{**row, "rate": 5}, {**row, "rate": 7}])

		purchase_return = make_return(receipt.name)
		purchase_return.set("items", purchase_return.items[1:])
		purchase_return.insert().submit()

		# The row received at 7 goes back at 7, not at the receipt's average of 6.
		self.assertEqual(stock_value_change(purchase_return), Decimal("-70"))

	def test_the_patch_links_old_entries_only_to_the_one_row_of_their_item_and_location(self):
		item = self._tracked_item()
		shop = make_location("Shop")
		now = now_datetime()
		move_stock(item, "MaterialReceipt", 10, add_to_date(now, hours=-2), to_location=shop, rate=1)
		row = {"item": item, "quantity": 10}
		receipt = self._receipt(
			add_to_date(now, hours=-1),
			[
				{**row, "location": "Stores", "rate": 5},
				{**row, "location": "Stores", "rate": 6},
				{**row, "location": shop, "rate": 7},
			],
		)
		entries = {"reference_type": receipt.doctype, "reference_name": receipt.name}
		frappe.db.set_value("Books Stock Ledger Entry", entries, "reference_row", None)

		link_stock_ledger_entries_to_rows.execute()

		linked = frappe.get_all(
			"Books Stock Ledger Entry", filters=entries, fields=["location", "reference_row"]
		)
		self.assertEqual(
			{(entry.location, entry.reference_row) for entry in linked},
			{("Stores", None), (shop, receipt.items[2].name)},
		)
		purchase_return = make_return(receipt.name)
		purchase_return.set("items", purchase_return.items[2:])
		purchase_return.insert().submit()
		# The linked row goes back at 7, not at the receipt's average, which would take the stock at 1.
		self.assertEqual(stock_value_change(purchase_return), Decimal("-70"))

	def test_purchase_return_cannot_exceed_the_received_quantity(self):
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			make_account("Received", root_type="Liability").name,
			make_account("COGS", root_type="Expense").name,
		)
		item = make_item(
			make_account("Income", root_type="Income").name,
			make_account("Received", root_type="Liability").name,
			track_item=1,
		)
		make_receipt(item.name, quantity=5, rate=10)
		receipt = make_receipt(item.name, quantity=2, rate=10)

		with self.assertRaisesRegex(frappe.ValidationError, "exceed the quantity of 2 in"):
			make_receipt(item.name, quantity=-3, rate=10, return_against=receipt.name)

	def test_invoice_and_return_are_mapped_from_a_receipt(self):
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			make_account("Received", root_type="Liability").name,
			make_account("COGS", root_type="Expense").name,
		)
		item = make_item(
			make_account("Income", root_type="Income").name,
			make_account("Received", root_type="Liability").name,
			track_item=1,
		)
		receipt = make_receipt(item.name, quantity=2, rate=10)
		payable = frappe.db.get_value("Books Party", receipt.party, "default_account")

		invoice = make_purchase_invoice(receipt.name)
		purchase_return = make_return(receipt.name)

		self.assertEqual(
			(invoice.doctype, invoice.back_reference, invoice.account, invoice.grand_total),
			("Books Purchase Invoice", receipt.name, payable, 20),
		)
		self.assertEqual(
			(purchase_return.doctype, purchase_return.return_against, purchase_return.items[0].quantity),
			("Books Purchase Receipt", receipt.name, -2),
		)

	def test_a_discounted_receipt_values_its_stock_net_of_the_discount(self):
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			make_account("Received", root_type="Liability").name,
			make_account("COGS", root_type="Expense").name,
		)
		item = make_item(
			make_account("Income", root_type="Income").name,
			make_account("Received", root_type="Liability").name,
			track_item=1,
		)
		# 2 x 100 less 10%, or less 30.
		for discount, value in (({"item_discount_percent": 10}, 180), ({"item_discount_amount": 30}, 170)):
			with self.subTest(discount=discount):
				receipt = make_receipt(item.name, quantity=2, rate=100, **discount)

				self.assertEqual(
					(receipt.items[0].amount, receipt.grand_total, stock_value_change(receipt)),
					(value, value, value),
				)
				self.assertEqual(make_purchase_invoice(receipt.name).grand_total, value)

	def test_a_bill_of_a_receipt_keeps_its_rate_when_its_date_changes(self):
		received = make_account("Received", root_type="Liability").name
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			received,
			make_account("COGS", root_type="Expense").name,
		)
		item = make_item(make_account("Income", root_type="Income").name, received, track_item=1, rate=12)
		receipt = make_receipt(item.name, quantity=2, rate=10)
		invoice = make_purchase_invoice(receipt.name)

		invoice.preview(changed=["date"])

		self.assertEqual(invoice.items[0].rate, 10)
		invoice.insert().submit()

	def test_receipt_is_billed_only_once(self):
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			make_account("Received", root_type="Liability").name,
			make_account("COGS", root_type="Expense").name,
		)
		item = make_item(
			make_account("Income", root_type="Income").name,
			make_account("Received", root_type="Liability").name,
			track_item=1,
		)
		receipt = make_receipt(item.name, quantity=2, rate=10)
		first = make_purchase_invoice(receipt.name).insert()
		again = make_purchase_invoice(receipt.name).insert()

		first.submit()

		self.assertRaisesRegex(frappe.ValidationError, "exceed the quantity of 2", again.submit)

	def test_receipt_comes_from_a_supplier(self):
		item = make_item(
			make_account("Income", root_type="Income").name,
			make_account("Received", root_type="Liability").name,
			track_item=1,
		)
		customer = make_party(make_account("Receivable", account_type="Receivable").name)
		receipt = frappe.get_doc(
			{
				"doctype": "Books Purchase Receipt",
				"party": customer.name,
				"date": now_datetime(),
				"items": [{"item": item.name, "location": "Stores", "quantity": 1, "rate": 10}],
			}
		)

		self.assertRaisesRegex(frappe.ValidationError, "must be a Supplier", receipt.insert)

	def test_receipt_names_missing_serial_numbers_from_the_item_series(self):
		prefix = f"S{frappe.generate_hash(length=6)}-"
		received = make_account("Received", root_type="Liability")
		income = make_account("Income", root_type="Income")
		item = make_item(
			income.name,
			received.name,
			track_item=1,
			has_serial_number=1,
			serial_number_series=prefix,
		)
		typed = unique_name("SN")
		payable = make_account("Payable", root_type="Liability", account_type="Payable")
		row = {"item": item.name, "location": "Stores", "quantity": 3, "rate": 10}
		receipt = frappe.get_doc(
			{
				"doctype": "Books Purchase Receipt",
				"party": make_party(payable.name, role="Supplier").name,
				"date": now_datetime(),
				"items": [{**row, "serial_number": typed}, {**row, "quantity": 1}],
			}
		)

		receipt.preview()
		self.assertEqual([row.serial_number for row in receipt.items], [typed, None])

		receipt.insert()
		self.assertEqual(
			receipt.items[0].serial_number.splitlines(), [typed, f"{prefix}1001", f"{prefix}1002"]
		)
		self.assertEqual(receipt.items[1].serial_number, f"{prefix}1003")

	def test_receipt_is_returned_at_its_conversion_factor_after_the_item_changes_it(self):
		receipt = receive_a_box_of_12_now_6()

		purchase_return = make_return(receipt.name).insert()
		purchase_return.submit()

		row = purchase_return.items[0]
		self.assertEqual((row.unit_conversion_factor, row.quantity), (12, -12))
		self.assertEqual(stock_value(row.item), 0)

	def test_receipt_return_takes_the_conversion_factor_of_its_row(self):
		receipt = receive_a_box_of_12_now_6()
		purchase_return = make_return(receipt.name)
		purchase_return.items[0].unit_conversion_factor = 11.9996

		row = purchase_return.insert().items[0]
		self.assertEqual((row.unit_conversion_factor, row.quantity), (12, -12))

	def test_receipt_return_keeps_the_unit_of_its_row(self):
		receipt = receive_a_box_of_12_now_6()
		purchase_return = make_return(receipt.name)
		purchase_return.items[0].update({"transfer_unit": None, "transfer_quantity": None})

		self.assertRaisesRegex(
			frappe.ValidationError, "must have the item and unit of its row", purchase_return.insert
		)

	def test_return_goes_back_to_the_supplier_of_its_receipt(self):
		receipt = make_receipt(self._tracked_item(), quantity=2, rate=10)
		purchase_return = make_return(receipt.name)
		purchase_return.party = make_party(
			make_account("Payable", root_type="Liability", account_type="Payable").name, role="Supplier"
		).name

		self.assertRaisesRegex(frappe.ValidationError, "same party as its original", purchase_return.insert)

	def test_invoice_made_from_a_receipt_bills_its_supplier(self):
		receipt = make_receipt(self._tracked_item(), quantity=2, rate=10)
		invoice = make_purchase_invoice(receipt.name)
		invoice.party = make_party(
			make_account("Payable", root_type="Liability", account_type="Payable").name, role="Supplier"
		).name

		self.assertRaisesRegex(frappe.ValidationError, "must use its party", invoice.insert().submit)

	def test_receipt_drops_the_series_serial_numbers_past_a_lowered_quantity(self):
		prefix = f"S{frappe.generate_hash(length=6)}-"
		receipt = series_receipt(prefix, quantity=3).insert()

		receipt.items[0].update({"quantity": 2, "transfer_quantity": None})
		receipt.save()

		self.assertEqual(receipt.items[0].serial_number.splitlines(), [f"{prefix}1001", f"{prefix}1002"])

	def test_receipt_keeps_a_scanned_serial_number_named_like_its_series(self):
		prefix = f"S{frappe.generate_hash(length=6)}-"
		receipt = series_receipt(prefix, quantity=1).insert()
		receipt.items[0].serial_number += f"\n{prefix}4000"

		self.assertRaisesRegex(frappe.ValidationError, "Need 1 Serial Numbers", receipt.save)

	def test_receipt_refuses_typed_serial_numbers_past_its_quantity(self):
		typed = "\n".join(unique_name("SER") for _ in range(3))
		receipt = series_receipt(f"S{frappe.generate_hash(length=6)}-", quantity=2, serial_number=typed)

		self.assertRaisesRegex(frappe.ValidationError, "Need 2 Serial Numbers", receipt.insert)

	def _receipt(self, date, items):
		payable = make_account("Payable", root_type="Liability", account_type="Payable")
		receipt = frappe.get_doc(
			{
				"doctype": "Books Purchase Receipt",
				"party": make_party(payable.name, role="Supplier").name,
				"date": date,
				"items": items,
			}
		).insert()
		receipt.submit()
		return receipt

	def _tracked_item(self):
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			make_account("Received", root_type="Liability").name,
			make_account("COGS", root_type="Expense").name,
		)
		income = make_account("Income", root_type="Income").name
		return make_item(income, make_account("Received", root_type="Liability").name, track_item=1).name


def series_receipt(prefix, **row):
	"""An unsaved receipt of an item that names its serial numbers from the series of the prefix."""
	item = make_item(
		make_account("Income", root_type="Income").name,
		make_account("Received", root_type="Liability").name,
		track_item=1,
		has_serial_number=1,
		serial_number_series=prefix,
	)
	payable = make_account("Payable", root_type="Liability", account_type="Payable")
	return frappe.get_doc(
		{
			"doctype": "Books Purchase Receipt",
			"party": make_party(payable.name, role="Supplier").name,
			"date": now_datetime(),
			"items": [{"item": item.name, "location": "Stores", "rate": 10, **row}],
		}
	)


def receive_a_box_of_12_now_6():
	"""Receive 1 Box of 12 of a new stock item at 10 a unit, then change its Box to 6."""
	received = make_account("Received", root_type="Liability").name
	set_inventory_accounts(
		make_account("Stock", account_type="Stock").name,
		received,
		make_account("COGS", root_type="Expense").name,
	)
	box = make_uom("Box")
	item = make_item(
		make_account("Income", root_type="Income").name,
		received,
		track_item=1,
		uom_conversions=[{"uom": box, "conversion_factor": 12}],
	)
	receipt = make_receipt(item.name, quantity=None, rate=10, transfer_unit=box, transfer_quantity=1)
	item.uom_conversions[0].conversion_factor = 6
	item.save()
	return receipt


def make_receipt(item, quantity, rate, return_against=None, date=None, **row):
	if return_against:
		supplier = frappe.db.get_value("Books Purchase Receipt", return_against, "party")
	else:
		payable = make_account("Payable", root_type="Liability", account_type="Payable")
		supplier = make_party(payable.name, role="Supplier").name
	receipt = frappe.get_doc(
		{
			"doctype": "Books Purchase Receipt",
			"party": supplier,
			"date": date or now_datetime(),
			"return_against": return_against,
			"items": [{"item": item, "location": "Stores", "quantity": quantity, "rate": rate, **row}],
		}
	).insert()
	receipt.submit()
	return receipt


def stock_value_change(transaction):
	values = frappe.get_all(
		"Books Stock Ledger Entry",
		filters={"reference_type": transaction.doctype, "reference_name": transaction.name},
		pluck="value_change",
	)
	return sum(Decimal(str(value)) for value in values)


def move_stock(item, movement_type, quantity, date, **row):
	values = {"doctype": "Books Stock Movement", "movement_type": movement_type, "date": date}
	frappe.get_doc({**values, "items": [{"item": item, "quantity": quantity, **row}]}).insert().submit()


def stock_value(item):
	"""The item's stock value in Stores, from its latest stock ledger entry."""
	value = frappe.db.get_value(
		"Books Stock Ledger Entry",
		{"item": item, "location": "Stores"},
		"balance_value",
		order_by="date desc, name desc",
	)
	return Decimal(str(value))
