import frappe
from frappe.permissions import add_user_permission
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, now_datetime, nowdate

from frappe_books.frappe_books.doctype.books_delivery_note.books_delivery_note import make_sales_invoice
from frappe_books.frappe_books.doctype.books_delivery_note.test_books_delivery_note import (
	make_batch,
	seed_stock,
)
from frappe_books.frappe_books.doctype.books_purchase_receipt.test_books_purchase_receipt import (
	set_inventory_accounts,
)
from frappe_books.frappe_books.doctype.books_stock_entry.test_books_stock_entry import (
	movement_values,
)
from frappe_books.inventory.availability import (
	get_stock_location,
	get_stock_quantities,
	stock_shortfalls,
	validate_pos_stock,
)
from frappe_books.inventory.stock_levels import stock_levels
from frappe_books.tests.accounting import (
	ensure_user,
	make_account,
	make_customer,
	make_item,
	make_warehouse,
	posting_values,
)

NO_ROLE_USER = "books-availability-no-role@example.com"
CASHIER = "books-availability-cashier@example.com"


class IntegrationTestStockAvailability(IntegrationTestCase):
	def setUp(self):
		self.income = make_account("Income", root_type="Income").name
		received = make_account("Received", root_type="Liability")
		self.make_item = lambda **values: make_item(self.income, received.name, **values).name
		frappe.db.set_single_value("Books Defaults", "delivery_note_location", "Stores")

	def test_sales_lack_what_tracked_items_and_batches_miss_where_they_ship_from(self):
		pen, ink = self.make_item(is_stock_item=1), self.make_item(is_stock_item=1, has_batch_no=1)
		service = make_item(self.income, make_account("Expense", root_type="Expense").name).name
		batch = make_batch(ink)
		seed_stock(pen, quantity=5, rate=10)
		seed_stock(ink, quantity=2, rate=10, batch=batch)
		sale = self._rows_sale([(pen, None, 3), (pen, None, 3), (ink, batch, 2), (service, None, 9)])

		self.assertEqual(
			stock_shortfalls(sale),
			[
				{
					"item_code": pen,
					"batch_no": None,
					"required": 6,
					"available": 5,
					"shortfall": 1,
					"message": f"Insufficient stock for {pen} in Stores. Available: 5; required: 6.",
				}
			],
		)

	def test_stock_that_arrives_after_the_sale_does_not_count(self):
		pen = self.make_item(is_stock_item=1)
		seed_stock(pen, quantity=5, rate=10, date=add_days(now_datetime(), 2))
		sale = self._rows_sale([(pen, None, 1)], posting=now_datetime())

		self.assertEqual([row["shortfall"] for row in stock_shortfalls(sale)], [1])

	def test_a_pos_sale_counts_the_stock_there_is_at_checkout(self):
		pen = self.make_item(is_stock_item=1)
		seed_stock(pen, quantity=5, rate=10)
		frappe.db.set_single_value("Books POS Settings", {"warehouse": "Stores", "pos_profile": None})
		sale = self._sale(pen, None, quantity=5)
		sale.update({"is_pos": 1, "posting_date": add_days(now_datetime(), -2).date()})

		self.assertEqual(sale.get_stock_shortfalls(), [])

	def test_a_pos_sale_is_priced_for_its_stock_check_as_at_checkout(self):
		frappe.db.set_single_value("Books Accounting Settings", "enable_pricing_rule", 1)
		pen = self.make_item(is_stock_item=1)
		seed_stock(pen, quantity=5, rate=10, date=add_days(now_datetime(), -3))
		frappe.db.set_single_value("Books POS Settings", {"warehouse": "Stores", "pos_profile": None})
		frappe.get_doc(
			{
				"doctype": "Books Pricing Rule",
				"title": "Free pen from today",
				"items": [{"item_code": pen, "uom": "Unit"}],
				"price_or_product_discount": "Product",
				"free_item": pen,
				"free_qty": 1,
				"free_item_uom": "Unit",
				"priority": "10",
				"valid_from": nowdate(),
			}
		).insert()
		sale = self._rows_sale([(pen, None, 5)], posting=add_days(now_datetime(), -2), is_pos=1)

		self.assertEqual([row["required"] for row in sale.get_stock_shortfalls()], [6])

	def test_the_pos_cart_is_told_of_the_stock_and_batch_an_edit_of_what_a_row_ships_needs(self):
		pen, ink = self.make_item(is_stock_item=1), self.make_item(is_stock_item=1, has_batch_no=1)
		seed_stock(pen, quantity=2, rate=10)
		frappe.db.set_single_value("Books POS Settings", {"warehouse": "Stores", "pos_profile": None})
		sale = self._rows_sale([(pen, None, 3), (ink, None, 1)], is_pos=1)
		pen_row, ink_row = sale.items
		pen_row.name, ink_row.name = "pen-row", "ink-row"

		with self.assertRaisesRegex(frappe.ValidationError, "Insufficient stock"):
			sale.preview(changed=["items.pen-row.stock_qty"], check_row="pen-row")
		with self.assertRaisesRegex(frappe.ValidationError, "select a batch"):
			sale.preview(changed=["items.ink-row.item_code"], check_row="ink-row")
		# A rate edit changes nothing the row ships, so neither row is refused for its stock or batch.
		sale.preview(changed=["items.pen-row.price_list_rate"], check_row="pen-row")
		sale.preview(changed=["items.ink-row.price_list_rate"], check_row="ink-row")

	def test_a_sale_billing_its_delivery_note_needs_no_stock_again(self):
		ink = self.make_item(is_stock_item=1, has_batch_no=1)
		batch = make_batch(ink)
		seed_stock(ink, quantity=12, rate=10, batch=batch)
		stock = make_account("Shipped Stock", account_type="Stock").name
		set_inventory_accounts(stock, make_account("Shipped", root_type="Liability").name, self.income)
		row = {"item_code": ink, "batch_no": batch, "warehouse": "Stores", "qty": 6, "rate": 25}
		customer = make_customer(make_account("Receivable", account_type="Receivable").name).name
		note = frappe.get_doc({"doctype": "Books Delivery Note", "customer": customer, "items": [row, row]})
		note.insert().submit()

		make_sales_invoice(note.name).insert()

	def test_a_user_who_cannot_read_the_billed_delivery_note_is_told_its_rows_need_stock(self):
		pen = self.make_item(is_stock_item=1)
		seed_stock(pen, quantity=2, rate=10)
		frappe.db.set_single_value("Books POS Settings", {"warehouse": "Stores", "pos_profile": None})
		stock = make_account("Shipped Stock", account_type="Stock").name
		set_inventory_accounts(stock, make_account("Shipped", root_type="Liability").name, self.income)
		row = {"item_code": pen, "warehouse": "Stores", "qty": 2, "rate": 25}
		customer = make_customer(make_account("Receivable", account_type="Receivable").name).name
		note = frappe.get_doc({"doctype": "Books Delivery Note", "customer": customer, "items": [row]})
		note.insert().submit()
		sale = make_sales_invoice(note.name)
		sale.is_pos = 1

		self.assertEqual(sale.get_stock_shortfalls(), [])
		with self.set_user(ensure_user(CASHIER, "Books Cashier")):
			self.assertEqual([row["item_code"] for row in sale.get_stock_shortfalls()], [pen])

	def test_a_backdated_sale_cannot_take_stock_that_left_after_it(self):
		pen = self.make_item(is_stock_item=1)
		seed_stock(pen, quantity=5, rate=10, date=add_days(now_datetime(), -3))
		row = {"item_code": pen, "s_warehouse": "Stores", "qty": 4, "basic_rate": 10}
		issue = movement_values("Material Issue", [row])
		frappe.get_doc({**issue, **posting_values(add_days(now_datetime(), -1))}).insert().submit()
		sale = self._rows_sale([(pen, None, 3)], posting=add_days(now_datetime(), -2))

		# The transfer would leave the later issue short, so the sale gets only the lowest later balance.
		self.assertEqual([(row["available"], row["shortfall"]) for row in stock_shortfalls(sale)], [(1, 2)])

	def test_a_return_takes_no_stock(self):
		pen = self.make_item(is_stock_item=1)
		sale = self._rows_sale([(pen, None, 2)])
		sale.return_against = "SINV-RETURNED"

		self.assertEqual(stock_shortfalls(sale), [])

	def test_a_pos_draft_saves_with_stock_received_after_it_was_started(self):
		ink = self.make_item(is_stock_item=1, has_batch_no=1)
		batch = make_batch(ink)
		frappe.db.set_single_value("Books POS Settings", {"warehouse": "Stores", "pos_profile": None})
		sale = self._sale(ink, batch, quantity=1)
		sale.update({"is_pos": 1, **posting_values(add_days(now_datetime(), -1))})
		seed_stock(ink, quantity=1, rate=10, batch=batch)

		sale.insert()

	def test_sale_shortfalls_are_given_from_the_rows_as_edited_to_its_editors(self):
		pen = self.make_item(is_stock_item=1)
		seed_stock(pen, quantity=5, rate=10)
		sale = self._sale(pen, None, quantity=6)

		self.assertEqual([row["shortfall"] for row in sale.get_stock_shortfalls()], [1])
		with self.set_user(ensure_user(NO_ROLE_USER)), self.assertRaises(frappe.PermissionError):
			sale.get_stock_shortfalls()

	def test_pos_sales_ship_from_the_pos_inventory(self):
		location = make_warehouse("Counter")
		frappe.db.set_single_value("Books POS Settings", {"warehouse": location.name, "pos_profile": None})

		self.assertEqual(get_stock_location("Books Sales Invoice", is_pos=True), location.name)
		self.assertEqual(get_stock_location("Books Sales Invoice"), "Stores")

	def test_stock_is_given_per_item_and_batch_at_a_location(self):
		ink = self.make_item(is_stock_item=1, has_batch_no=1)
		batch = make_batch(ink)
		seed_stock(ink, quantity=4, rate=10, batch=batch)

		levels = stock_levels([ink], "Stores")

		self.assertEqual(dict(levels), {(ink, batch): 4})

	def test_stock_quantities_are_given_per_item_and_batch_to_ledger_readers(self):
		pen, ink = self.make_item(is_stock_item=1), self.make_item(is_stock_item=1, has_batch_no=1)
		batch = make_batch(ink)
		seed_stock(pen, quantity=5, rate=10)
		seed_stock(ink, quantity=4, rate=10, batch=batch)

		quantities = get_stock_quantities("Stores", [pen, ink])

		self.assertCountEqual(
			quantities,
			[
				{"item_code": pen, "batch_no": None, "actual_qty": 5},
				{"item_code": ink, "batch_no": batch, "actual_qty": 4},
			],
		)
		self.assertIn({"item_code": pen, "batch_no": None, "actual_qty": 5}, get_stock_quantities("Stores"))
		self.assertEqual(get_stock_quantities(make_warehouse("Empty Shelf").name, [pen]), [])
		with self.set_user(ensure_user(NO_ROLE_USER)), self.assertRaises(frappe.PermissionError):
			get_stock_quantities("Stores", [pen])

	def test_locations_are_given_for_invoices_to_their_readers(self):
		self.assertRaises(frappe.ValidationError, get_stock_location, "Books Payment Entry")
		with self.set_user(ensure_user(NO_ROLE_USER)), self.assertRaises(frappe.PermissionError):
			get_stock_location("Books Sales Invoice")

	def test_a_sales_rows_take_no_more_of_their_batch_than_is_in_stock(self):
		ink = self.make_item(is_stock_item=1, has_batch_no=1)
		batch = make_batch(ink)
		seed_stock(ink, quantity=10, rate=10, batch=batch)
		sale = self._sale(ink, batch, quantity=6)
		sale.append("items", {"item_code": ink, "batch_no": batch, "qty": 6, "price_list_rate": 10})

		with self.assertRaises(frappe.ValidationError) as raised:
			sale.insert()
		self.assertEqual(
			str(raised.exception),
			f"Insufficient stock for {ink} in Stores for batch {batch}. Available: 10; required: 12.",
		)
		sale.items[1].qty = 4
		sale.insert()

	def test_a_saved_sales_batch_is_checked_again_only_when_its_rows_are_edited(self):
		ink = self.make_item(is_stock_item=1, has_batch_no=1)
		batch = make_batch(ink)
		seed_stock(ink, quantity=3, rate=10, batch=batch)
		sale = self._sale(ink, batch, quantity=3).insert()
		issue = frappe.get_doc(
			movement_values(
				"Material Issue",
				[{"item_code": ink, "batch_no": batch, "s_warehouse": "Stores", "qty": 2, "basic_rate": 10}],
			)
		).insert()
		issue.submit()

		sale.terms = "Kept as it was entered"
		sale.save()
		sale.items[0].qty = 2
		self.assertRaisesRegex(frappe.ValidationError, "Available: 1; required: 2.", sale.save)

	def test_a_pos_sale_takes_no_more_than_the_pos_location_holds(self):
		pen = self.make_item(is_stock_item=1)
		seed_stock(pen, quantity=1, rate=10)
		frappe.db.set_single_value("Books POS Settings", {"warehouse": "Stores", "pos_profile": None})

		self.assertRaisesRegex(
			frappe.ValidationError,
			"Available: 1; required: 2.",
			validate_pos_stock,
			self._rows_sale([(pen, None, 2)], is_pos=1),
		)

	def test_a_cashier_is_told_only_of_stock_they_may_read(self):
		pen = self.make_item(is_stock_item=1)
		seed_stock(pen, quantity=1, rate=10)
		frappe.db.set_single_value("Books POS Settings", {"warehouse": "Stores", "pos_profile": None})
		cashier = ensure_user(CASHIER, "Books Cashier")
		add_user_permission("Books Warehouse", make_warehouse("Back Room").name, cashier)
		sale = self._sale(pen, None, quantity=1)
		sale.is_pos = 1

		self.assertEqual(sale.get_stock_shortfalls(), [])
		with self.set_user(cashier):
			self.assertEqual([row["available"] for row in sale.get_stock_shortfalls()], [0])

	def test_the_pos_stock_check_counts_stock_the_cashier_cannot_read(self):
		pen = self.make_item(is_stock_item=1)
		seed_stock(pen, quantity=1, rate=10)
		frappe.db.set_single_value("Books POS Settings", {"warehouse": "Stores", "pos_profile": None})
		cashier = ensure_user(CASHIER, "Books Cashier")
		add_user_permission("Books Warehouse", make_warehouse("Back Room").name, cashier)
		sale = frappe.get_doc(
			{"doctype": "Books Sales Invoice", "is_pos": 1, "items": [{"item_code": pen, "stock_qty": 1}]}
		)

		with self.set_user(cashier):
			validate_pos_stock(sale)

	def _sale(self, item, batch, quantity):
		receivable = make_account("Receivable", account_type="Receivable").name
		return frappe.get_doc(
			{
				"doctype": "Books Sales Invoice",
				"customer": make_customer(receivable).name,
				"items": [{"item_code": item, "batch_no": batch, "qty": quantity, "price_list_rate": 10}],
			}
		)

	def _rows_sale(self, rows, posting=None, is_pos=0):
		"""An unsaved sale of (item, batch, stock quantity) rows, posted at `posting` when given."""
		posting_values = {"posting_date": posting.date(), "posting_time": posting.time()} if posting else {}
		return frappe.get_doc(
			{
				"doctype": "Books Sales Invoice",
				"is_pos": is_pos,
				**posting_values,
				"items": [
					{"item_code": item, "batch_no": batch, "stock_qty": quantity}
					for item, batch, quantity in rows
				],
			}
		)
