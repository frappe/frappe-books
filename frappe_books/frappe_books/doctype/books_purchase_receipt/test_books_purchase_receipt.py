# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from frappe_books.accounting.party import party_account
from frappe_books.frappe_books.doctype.books_purchase_receipt.books_purchase_receipt import (
	make_purchase_invoice,
	make_return,
)
from frappe_books.patches import link_stock_ledger_entries_to_rows
from frappe_books.tests.accounting import (
	ledger_entries,
	make_account,
	make_customer,
	make_item,
	make_supplier,
	make_warehouse,
	posting_values,
	set_inventory_accounts,
	stock_quantity,
	unique_name,
)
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
		party = make_supplier(payable.name)
		item = make_item(income.name, received.name, is_stock_item=1)
		set_inventory_accounts(stock.name, received.name, cogs.name)

		receipt = frappe.get_doc(
			{
				"doctype": "Books Purchase Receipt",
				"supplier": party.name,
				"items": [{"item_code": item.name, "warehouse": "Stores", "qty": 4, "rate": 25}],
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
			is_stock_item=1,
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
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			make_account("Received", root_type="Liability").name,
			make_account("COGS", root_type="Expense").name,
		)
		item = make_item(
			make_account("Income", root_type="Income").name,
			make_account("Received", root_type="Liability").name,
			is_stock_item=1,
		).name
		now = now_datetime()
		receipt = make_receipt(item, quantity=1, rate=100, date=add_to_date(now, hours=-3))
		move_stock(item, "Material Issue", 1, add_to_date(now, hours=-2), s_warehouse="Stores")
		move_stock(
			item, "Material Receipt", 2, add_to_date(now, hours=-1), t_warehouse="Stores", basic_rate=1
		)

		purchase_return = make_receipt(item, quantity=-1, rate=100, return_against=receipt.name)

		# No stock is left at 100, so the return takes stock at 1, as ERPNext does, and none goes below zero.
		self.assertEqual(stock_value_change(purchase_return), Decimal("-1"))
		self.assertEqual(stock_value(item), Decimal("1"))

	def test_purchase_return_takes_the_stock_at_its_receipt_rate_not_its_rounded_value(self):
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			make_account("Received", root_type="Liability").name,
			make_account("COGS", root_type="Expense").name,
		)
		item = make_item(
			make_account("Income", root_type="Income").name,
			make_account("Received", root_type="Liability").name,
			is_stock_item=1,
		).name
		now = now_datetime()
		move_stock(
			item, "Material Receipt", 3, add_to_date(now, hours=-2), t_warehouse="Stores", basic_rate=5
		)
		# 3 at 0.333 is worth 1.00, or 0.3333 each.
		receipt = make_receipt(item, quantity=3, rate="0.333", date=add_to_date(now, hours=-1))

		purchase_return = make_receipt(item, quantity=-1, rate="0.333", return_against=receipt.name)

		self.assertEqual(stock_value_change(purchase_return), Decimal("-0.33"))

	def test_purchase_return_of_free_stock_sends_it_back_at_zero(self):
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			make_account("Received", root_type="Liability").name,
			make_account("COGS", root_type="Expense").name,
		)
		item = make_item(
			make_account("Income", root_type="Income").name,
			make_account("Received", root_type="Liability").name,
			is_stock_item=1,
		).name
		now = now_datetime()
		move_stock(
			item, "Material Receipt", 1, add_to_date(now, hours=-3), t_warehouse="Stores", basic_rate=100
		)
		receipt = make_receipt(item, quantity=1, rate=0, date=add_to_date(now, hours=-1))

		purchase_return = make_receipt(item, quantity=-1, rate=0, return_against=receipt.name)

		# The free unit goes back at zero, not at the 100 of the older unit, also once a repost restates it.
		self.assertEqual(stock_value_change(purchase_return), 0)
		move_stock(
			item, "Material Receipt", 1, add_to_date(now, hours=-2), t_warehouse="Stores", basic_rate=50
		)
		self.assertEqual(stock_value_change(purchase_return), 0)
		self.assertEqual(stock_value(item), Decimal("150"))

	def test_purchase_return_row_takes_back_stock_at_its_own_receipt_rows_rate(self):
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			make_account("Received", root_type="Liability").name,
			make_account("COGS", root_type="Expense").name,
		)
		item = make_item(
			make_account("Income", root_type="Income").name,
			make_account("Received", root_type="Liability").name,
			is_stock_item=1,
		).name
		now = now_datetime()
		make_receipt(item, quantity=10, rate=1, date=add_to_date(now, hours=-2))
		row = {"item_code": item, "warehouse": "Stores", "qty": 10}
		receipt = frappe.get_doc(
			{
				"doctype": "Books Purchase Receipt",
				"supplier": make_supplier(
					make_account("Payable", root_type="Liability", account_type="Payable").name
				).name,
				**posting_values(add_to_date(now, hours=-1)),
				"items": [{**row, "rate": 5}, {**row, "rate": 7}],
			}
		).insert()
		receipt.submit()

		purchase_return = make_return(receipt.name)
		purchase_return.set("items", purchase_return.items[1:])
		purchase_return.insert().submit()

		# The row received at 7 goes back at 7, not at the receipt's average of 6.
		self.assertEqual(stock_value_change(purchase_return), Decimal("-70"))

	def test_the_patch_links_old_entries_only_to_the_one_row_of_their_item_and_warehouse(self):
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			make_account("Received", root_type="Liability").name,
			make_account("COGS", root_type="Expense").name,
		)
		item = make_item(
			make_account("Income", root_type="Income").name,
			make_account("Received", root_type="Liability").name,
			is_stock_item=1,
		).name
		warehouse = make_warehouse("Shop").name
		now = now_datetime()
		move_stock(
			item, "Material Receipt", 10, add_to_date(now, hours=-2), t_warehouse=warehouse, basic_rate=1
		)
		row = {"item_code": item, "qty": 10}
		receipt = frappe.get_doc(
			{
				"doctype": "Books Purchase Receipt",
				"supplier": make_supplier(
					make_account("Payable", root_type="Liability", account_type="Payable").name
				).name,
				**posting_values(add_to_date(now, hours=-1)),
				"items": [
					{**row, "warehouse": "Stores", "rate": 5},
					{**row, "warehouse": "Stores", "rate": 6},
					{**row, "warehouse": warehouse, "rate": 7},
				],
			}
		).insert()
		receipt.submit()
		entries = {"voucher_type": receipt.doctype, "voucher_no": receipt.name}
		frappe.db.set_value("Books Stock Ledger Entry", entries, "voucher_detail_no", None)

		link_stock_ledger_entries_to_rows.execute()

		linked = frappe.get_all(
			"Books Stock Ledger Entry", filters=entries, fields=["warehouse", "voucher_detail_no"]
		)
		self.assertEqual(
			{(entry.warehouse, entry.voucher_detail_no) for entry in linked},
			{("Stores", None), (warehouse, receipt.items[2].name)},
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
			is_stock_item=1,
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
			is_stock_item=1,
		)
		receipt = make_receipt(item.name, quantity=2, rate=10)
		payable = party_account("Books Supplier", receipt.supplier)

		invoice = make_purchase_invoice(receipt.name)
		purchase_return = make_return(receipt.name)

		self.assertEqual(
			(invoice.doctype, invoice.credit_to, invoice.grand_total),
			("Books Purchase Invoice", payable, 20),
		)
		row = invoice.items[0]
		self.assertEqual(
			(row.purchase_receipt, row.pr_detail, row.qty, row.price_list_rate),
			(receipt.name, receipt.items[0].name, 2, 10),
		)
		self.assertEqual(
			(purchase_return.doctype, purchase_return.return_against, purchase_return.items[0].qty),
			("Books Purchase Receipt", receipt.name, -2),
		)

	def test_receipt_is_billed_only_once(self):
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			make_account("Received", root_type="Liability").name,
			make_account("COGS", root_type="Expense").name,
		)
		item = make_item(
			make_account("Income", root_type="Income").name,
			make_account("Received", root_type="Liability").name,
			is_stock_item=1,
		)
		receipt = make_receipt(item.name, quantity=2, rate=10)
		first = make_purchase_invoice(receipt.name).insert()
		again = make_purchase_invoice(receipt.name).insert()

		first.submit()

		self.assertRaisesRegex(frappe.ValidationError, "exceed the quantity of 2", again.submit)

	def test_an_invoice_of_a_receipt_keeps_its_rows_rate(self):
		received = make_account(
			"Received", root_type="Liability", account_type="Stock Received But Not Billed"
		)
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			received.name,
			make_account("COGS", root_type="Expense").name,
		)
		item = make_item(make_account("Income", root_type="Income").name, received.name, is_stock_item=1)
		receipt = make_receipt(item.name, quantity=2, rate=10)
		invoice = make_purchase_invoice(receipt.name)
		invoice.items[0].discount_amount = 1
		invoice.insert()

		self.assertRaisesRegex(frappe.ValidationError, "must keep the rate", invoice.submit)

	def test_a_bill_of_a_receipt_keeps_its_rate_when_its_date_changes(self):
		received = make_account(
			"Received", root_type="Liability", account_type="Stock Received But Not Billed"
		)
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			received.name,
			make_account("COGS", root_type="Expense").name,
		)
		item = make_item(
			make_account("Income", root_type="Income").name, received.name, is_stock_item=1, standard_rate=12
		)
		receipt = make_receipt(item.name, quantity=2, rate=10)
		invoice = make_purchase_invoice(receipt.name)

		invoice.preview(changed=["posting_date"])

		self.assertEqual(invoice.items[0].price_list_rate, 10)
		invoice.insert().submit()

	def test_receipt_is_billed_at_its_conversion_factor_after_the_item_changes_it(self):
		received = make_account(
			"Received", root_type="Liability", account_type="Stock Received But Not Billed"
		)
		receipt = receive_a_box_of_12_now_6(received.name)

		invoice = make_purchase_invoice(receipt.name).insert()
		invoice.submit()

		row = invoice.items[0]
		self.assertEqual((row.conversion_factor, row.stock_qty), (12, 12))
		entries = [
			*ledger_entries(receipt.doctype, receipt.name),
			*ledger_entries(invoice.doctype, invoice.name),
		]
		self.assertEqual(
			sum(
				Decimal(str(e.debit or 0)) - Decimal(str(e.credit or 0))
				for e in entries
				if e.account == received.name
			),
			0,
		)

	def test_receipt_is_returned_at_its_conversion_factor_after_the_item_changes_it(self):
		receipt = receive_a_box_of_12_now_6(make_account("Received", root_type="Liability").name)

		purchase_return = make_return(receipt.name).insert()
		purchase_return.submit()

		row = purchase_return.items[0]
		self.assertEqual((row.conversion_factor, row.stock_qty), (12, -12))
		self.assertEqual(stock_value(row.item_code), 0)

	def test_receipt_return_takes_the_conversion_factor_of_its_row(self):
		receipt = receive_a_box_of_12_now_6(make_account("Received", root_type="Liability").name)
		purchase_return = make_return(receipt.name)
		purchase_return.items[0].conversion_factor = 11.9996

		row = purchase_return.insert().items[0]
		self.assertEqual((row.conversion_factor, row.stock_qty), (12, -12))

	def test_return_goes_back_to_the_supplier_of_its_receipt(self):
		received = make_account("Received", root_type="Liability").name
		set_inventory_accounts(
			make_account("Stock", account_type="Stock").name,
			received,
			make_account("COGS", root_type="Expense", account_type="Cost of Goods Sold").name,
		)
		item = make_item(make_account("Income", root_type="Income").name, received, is_stock_item=1)
		receipt = make_receipt(item.name, quantity=2, rate=10)
		purchase_return = make_return(receipt.name)
		purchase_return.supplier = make_supplier(
			make_account("Payable", root_type="Liability", account_type="Payable").name
		).name

		self.assertRaisesRegex(frappe.ValidationError, "same party as its original", purchase_return.insert)

	def test_receipt_comes_from_a_supplier(self):
		item = make_item(
			make_account("Income", root_type="Income").name,
			make_account("Received", root_type="Liability").name,
			is_stock_item=1,
		)
		customer = make_customer(make_account("Receivable", account_type="Receivable").name)
		receipt = frappe.get_doc(
			{
				"doctype": "Books Purchase Receipt",
				"supplier": customer.name,
				"items": [{"item_code": item.name, "warehouse": "Stores", "qty": 1, "rate": 10}],
			}
		)

		self.assertRaisesRegex(frappe.ValidationError, "Could not find Supplier", receipt.insert)

	def test_receipt_names_missing_serial_numbers_from_the_item_series(self):
		prefix = f"S{frappe.generate_hash(length=6)}-"
		received = make_account("Received", root_type="Liability")
		income = make_account("Income", root_type="Income")
		item = make_item(
			income.name,
			received.name,
			is_stock_item=1,
			has_serial_no=1,
			serial_no_series=prefix,
		)
		typed = unique_name("SN")
		payable = make_account("Payable", root_type="Liability", account_type="Payable")
		row = {"item_code": item.name, "warehouse": "Stores", "qty": 3, "rate": 10}
		receipt = frappe.get_doc(
			{
				"doctype": "Books Purchase Receipt",
				"supplier": make_supplier(payable.name).name,
				"items": [{**row, "serial_no": typed}, {**row, "qty": 1}],
			}
		)

		receipt.preview()
		self.assertEqual([row.serial_no for row in receipt.items], [typed, None])

		receipt.insert()
		self.assertEqual(receipt.items[0].serial_no.splitlines(), [typed, f"{prefix}1001", f"{prefix}1002"])
		self.assertEqual(receipt.items[1].serial_no, f"{prefix}1003")

	def test_receipt_drops_the_series_serial_numbers_past_a_lowered_quantity(self):
		for series, suffix in (("", ""), (".####.-X", "-X")):
			prefix = f"S{frappe.generate_hash(length=6)}-"
			receipt = series_receipt(prefix + series, qty=3).insert()

			receipt.items[0].update({"qty": 2, "stock_qty": None})
			receipt.save()

			self.assertEqual(
				receipt.items[0].serial_no.splitlines(), [f"{prefix}1001{suffix}", f"{prefix}1002{suffix}"]
			)

	def test_receipt_keeps_a_scanned_serial_number_named_like_its_series(self):
		prefix = f"S{frappe.generate_hash(length=6)}-"
		receipt = series_receipt(prefix, qty=1).insert()
		receipt.items[0].serial_no += f"\n{prefix}4000"

		self.assertRaisesRegex(frappe.ValidationError, "Need 1 Serial Numbers", receipt.save)

	def test_receipt_refuses_typed_serial_numbers_past_its_quantity(self):
		typed = "\n".join(unique_name("SER") for _ in range(3))
		receipt = series_receipt(f"S{frappe.generate_hash(length=6)}-", qty=2, serial_no=typed)

		self.assertRaisesRegex(frappe.ValidationError, "Need 2 Serial Numbers", receipt.insert)


def receive_a_box_of_12_now_6(received_account):
	"""Receive 1 Box of 12 of a new stock item at 120, then change its Box to 6."""
	set_inventory_accounts(
		make_account("Stock", account_type="Stock").name,
		received_account,
		make_account("COGS", root_type="Expense").name,
	)
	item = make_item(make_account("Income", root_type="Income").name, received_account, is_stock_item=1)
	box = make_uom("Box")
	item.append("uoms", {"uom": box, "conversion_factor": 12})
	item.save()
	receipt = make_receipt(item.name, quantity=1, rate=120, uom=box)
	item.uoms[0].conversion_factor = 6
	item.save()
	return receipt


def series_receipt(series, **row):
	"""An unsaved receipt of an item that names its serial numbers from the series."""
	item = make_item(
		make_account("Income", root_type="Income").name,
		make_account("Received", root_type="Liability").name,
		is_stock_item=1,
		has_serial_no=1,
		serial_no_series=series,
	)
	payable = make_account("Payable", root_type="Liability", account_type="Payable")
	return frappe.get_doc(
		{
			"doctype": "Books Purchase Receipt",
			"supplier": make_supplier(payable.name).name,
			"items": [{"item_code": item.name, "warehouse": "Stores", "rate": 10, **row}],
		}
	)


def make_receipt(item, quantity, rate, return_against=None, date=None, **row):
	if return_against:
		supplier = frappe.db.get_value("Books Purchase Receipt", return_against, "supplier")
	else:
		supplier = make_supplier(
			make_account("Payable", root_type="Liability", account_type="Payable").name
		).name
	receipt = frappe.get_doc(
		{
			"doctype": "Books Purchase Receipt",
			"supplier": supplier,
			**posting_values(date or now_datetime()),
			"return_against": return_against,
			"items": [{"item_code": item, "warehouse": "Stores", "qty": quantity, "rate": rate, **row}],
		}
	).insert()
	receipt.submit()
	return receipt


def stock_value_change(transaction):
	values = frappe.get_all(
		"Books Stock Ledger Entry",
		filters={"voucher_type": transaction.doctype, "voucher_no": transaction.name},
		pluck="stock_value_difference",
	)
	return sum(Decimal(str(value)) for value in values)


def move_stock(item, purpose, quantity, date, **row):
	values = {"doctype": "Books Stock Entry", "purpose": purpose, **posting_values(date)}
	frappe.get_doc({**values, "items": [{"item_code": item, "qty": quantity, **row}]}).insert().submit()


def stock_value(item):
	"""The item's stock value in Stores, from its latest stock ledger entry."""
	value = frappe.db.get_value(
		"Books Stock Ledger Entry",
		{"item_code": item, "warehouse": "Stores"},
		"stock_value",
		order_by="posting_datetime desc, name desc",
	)
	return Decimal(str(value))
