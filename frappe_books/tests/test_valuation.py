"""FIFO valuation of the stock ledger."""

import json
from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase
from frappe.utils import add_to_date, get_datetime, getdate, now_datetime

from frappe_books.company import company_value
from frappe_books.dates import posting_datetime
from frappe_books.frappe_books.doctype.books_stock_entry.test_books_stock_entry import (
	movement_values,
)
from frappe_books.inventory.valuation import next_state, same_rate
from frappe_books.patches import store_outgoing_entry_rates
from frappe_books.reports.stock import get_balance_data, get_ledger_data
from frappe_books.tests.accounting import make_account, make_item, make_warehouse, posting_values

CENT = Decimal("0.01")


class UnitTestFifoState(UnitTestCase):
	def test_receipt_adds_a_layer_at_its_rate(self):
		state = next_state(None, 5, 10, CENT)

		self.assertEqual(state_values(state), (50, 5, 50, [["5", "10"]]))

	def test_issue_consumes_the_oldest_layers_first(self):
		state = next_state(fifo_state(6, 80, [["4", "10"], ["2", "20"]]), -5, 99, CENT)

		self.assertEqual(state_values(state), (-60, 1, 20, [["1", "20"]]))

	def test_issue_beyond_the_stock_is_valued_at_its_own_rate(self):
		state = next_state(fifo_state(2, 20, [["2", "10"]]), -3, 7, CENT)

		self.assertEqual(state_values(state), (-27, -1, -7, []))

	def test_emptying_stock_clears_the_rounding_remainder(self):
		state = next_state(fifo_state("0.25", "0.01", [["0.25", "0.01"]]), "-0.25", "0.01", CENT)

		self.assertEqual(state_values(state), (Decimal("-0.01"), 0, 0, []))

	def test_fixed_outgoing_rate_takes_the_stock_at_that_rate(self):
		state = next_state(fifo_state(6, 80, [["4", "10"], ["2", "20"]]), -1, 99, CENT, outgoing_rate=20)

		self.assertEqual(state_values(state), (-20, 5, 60, [["4", "10"], ["1", "20"]]))

	def test_fixed_outgoing_rate_without_such_stock_takes_the_oldest_stock(self):
		state = next_state(fifo_state(6, 80, [["4", "10"], ["2", "20"]]), -2, 99, CENT, outgoing_rate=25)

		self.assertEqual(state_values(state), (-20, 4, 60, [["2", "10"], ["2", "20"]]))

	def test_issue_keeps_the_rate_it_left_at_unrounded(self):
		state = next_state(fifo_state(2500, "30.86", [["2500", "0.012345679"]]), -1, 0, CENT)

		self.assertEqual(state["stock_value_difference"], Decimal("-0.01"))
		self.assertEqual(state["incoming_rate"], Decimal("0.012345679"))

	def test_a_rate_read_back_as_the_nearest_float_is_the_same_rate(self):
		# SQLite stores 10,000,000.003333333 as a float, which reads back as ...334.
		self.assertTrue(same_rate(Decimal("10000000.003333333"), 10000000.003333334))
		self.assertFalse(same_rate(Decimal("0.004"), Decimal("0.006")))

	def test_value_is_rounded_half_up_to_the_currency_unit(self):
		self.assertEqual(next_state(None, 3, "3.335", CENT)["stock_value_difference"], Decimal("10.01"))
		self.assertEqual(next_state(None, 3, "3.335", Decimal(1))["stock_value_difference"], Decimal(10))


class IntegrationTestValuation(IntegrationTestCase):
	def setUp(self):
		income = make_account("Valuation Income", root_type="Income")
		received = make_account("Valuation Received", root_type="Liability")
		self.item = make_item(income.name, received.name, is_stock_item=1).name

	def test_fifo_balances_follow_receipts_and_issues(self):
		move(self.item, "Material Receipt", 5, 10)
		move(self.item, "Material Issue", 2, 10)

		entries = get_ledger_data({"item_code": self.item, "ascending": True})

		self.assertEqual(len(entries), 2)
		self.assertEqual(entries[-1]["qty_after_transaction"], 3)
		self.assertEqual(entries[-1]["stock_value"], Decimal("30.00"))
		self.assertEqual(entries[-1]["valuation_rate"], Decimal("10.00"))

	def test_stock_reports_keep_a_rate_below_a_cent(self):
		# 1000 grams at 0.012345679 each are worth 12.35, or 0.01235 a gram.
		move(self.item, "Material Receipt", 1000, "0.012345679")

		ledger = get_ledger_data({"item_code": self.item})
		balance = get_balance_data({"item_code": self.item})

		self.assertEqual(ledger[0]["valuation_rate"], Decimal("0.01235"))
		self.assertEqual(balance[0]["valuation_rate"], Decimal("0.01235"))

	def test_entry_takes_its_document_posting_date_and_time(self):
		posted = get_datetime("2060-05-04 10:11:12")
		receipt = move(self.item, "Material Receipt", 1, 10, posted)

		entry = ledger_entry(receipt)

		self.assertEqual(getdate(entry.posting_date), posted.date())
		self.assertEqual(posting_datetime(entry.posting_date, entry.posting_time), posted)
		self.assertEqual((get_datetime(entry.posting_datetime), entry.is_cancelled), (posted, 0))

	def test_transfer_moves_stock_at_the_cost_it_leaves_with(self):
		shop = make_warehouse("Shop").name
		move(self.item, "Material Receipt", 2, 10)
		move(self.item, "Material Receipt", 1, 20)
		row = {
			"item_code": self.item,
			"s_warehouse": "Stores",
			"t_warehouse": shop,
			"qty": 3,
			"basic_rate": 99,
		}
		transfer = frappe.get_doc(movement_values("Material Transfer", [row])).insert()
		transfer.submit()

		values = frappe.get_all(
			"Books Stock Ledger Entry",
			filters={"voucher_no": transfer.name},
			fields=["warehouse", "stock_value_difference"],
		)
		self.assertEqual(
			{entry.warehouse: Decimal(str(entry.stock_value_difference)) for entry in values},
			{"Stores": Decimal("-40"), shop: Decimal("40")},
		)

	def test_backdated_receipt_restates_later_issue(self):
		now = now_datetime()
		move(self.item, "Material Receipt", 5, 10, add_to_date(now, hours=-2))
		issue = move(self.item, "Material Issue", 3, 10, add_to_date(now, hours=-1))

		move(self.item, "Material Receipt", 2, 20, add_to_date(now, hours=-3))

		entry = ledger_entry(issue)
		self.assertEqual(Decimal(str(entry.stock_value_difference)), Decimal("-50"))
		self.assertEqual(entry.qty_after_transaction, 4)
		self.assertEqual(Decimal(str(entry.stock_value)), Decimal("40"))

	def test_cancelled_receipt_restates_later_issue(self):
		now = now_datetime()
		receipt = move(self.item, "Material Receipt", 2, 20, add_to_date(now, hours=-3))
		move(self.item, "Material Receipt", 5, 10, add_to_date(now, hours=-2))
		issue = move(self.item, "Material Issue", 3, 10, add_to_date(now, hours=-1))

		receipt.cancel()

		entry = ledger_entry(issue)
		self.assertEqual(Decimal(str(entry.stock_value_difference)), Decimal("-30"))
		self.assertEqual(entry.qty_after_transaction, 2)
		self.assertEqual(Decimal(str(entry.stock_value)), Decimal("20"))

	def test_backdated_issue_needs_stock_at_its_date_and_after(self):
		now = now_datetime()
		move(self.item, "Material Receipt", 5, 10, add_to_date(now, hours=-3))
		move(self.item, "Material Issue", 5, 10, add_to_date(now, hours=-1))
		move(self.item, "Material Receipt", 5, 10, now)

		for hours in (-4, -2):
			with self.subTest(hours=hours):
				self.assertRaisesRegex(
					frappe.ValidationError,
					"Insufficient stock",
					move,
					self.item,
					"Material Issue",
					2,
					10,
					add_to_date(now, hours=hours),
				)
		move(self.item, "Material Issue", 5, 10, add_to_date(now, hours=1))

	def test_stock_moves_at_its_unrounded_rate_through_reposts_and_cancels(self):
		now = now_datetime()
		receipt = move(self.item, "Material Receipt", 2500, "0.012345679", add_to_date(now, hours=-3))
		issue = move(self.item, "Material Issue", 1, 0, add_to_date(now, hours=-2))
		shop = make_warehouse("Shop").name
		row = {"item_code": self.item, "s_warehouse": "Stores", "t_warehouse": shop, "qty": 3}
		transfer = frappe.get_doc(
			{**movement_values("Material Transfer", [row]), **posting_values(add_to_date(now, hours=-1))}
		).insert()
		transfer.submit()
		moved = [receipt, issue, transfer]
		self.assert_moved_at("0.012345679", issue, transfer, moved)

		# A back-dated receipt at 0.02 restates the issue and the transfer, and its cancel undoes that.
		earlier = move(self.item, "Material Receipt", 10, "0.02", add_to_date(now, hours=-4))
		self.assert_moved_at("0.02", issue, transfer, [*moved, earlier])
		earlier.cancel()
		self.assert_moved_at("0.012345679", issue, transfer, moved)

	def test_a_new_rate_out_reaches_the_stock_it_moved_though_its_value_stays(self):
		now = now_datetime()
		move(self.item, "Material Receipt", 2, "0.006", add_to_date(now, hours=-3))
		shop = make_warehouse("Shop").name
		row = {"item_code": self.item, "s_warehouse": "Stores", "t_warehouse": shop, "qty": 2}
		transfer = frappe.get_doc(
			{**movement_values("Material Transfer", [row]), **posting_values(add_to_date(now, hours=-1))}
		).insert()
		transfer.submit()

		# The transfer now takes the earlier stock at 0.004; its value stays 0.01 either way.
		move(self.item, "Material Receipt", 2, "0.004", add_to_date(now, hours=-4))

		self.assertEqual(entry_rates(transfer), {"Stores": Decimal("0.004"), shop: Decimal("0.004")})

	def test_an_issue_row_is_worth_what_its_entries_posted(self):
		move(self.item, "Material Receipt", 3, "0.334")
		issues = [move(self.item, "Material Issue", 1, 0) for _ in range(3)]

		# 1.00 came in, so the last issue clears 0.34, though 0.334 a unit is 0.33.
		self.assertEqual([issue.reload().items[0].amount for issue in issues], [0.33, 0.33, 0.34])

	def test_a_transfer_adds_the_value_its_source_takes_out(self):
		now = now_datetime()
		receipt = move(self.item, "Material Receipt", 3, "0.334", add_to_date(now, hours=-4))
		issues = [move(self.item, "Material Issue", 1, 0, add_to_date(now, hours=-3)) for _ in range(2)]
		shop = make_warehouse("Shop").name
		row = {"item_code": self.item, "s_warehouse": "Stores", "t_warehouse": shop, "qty": 1}
		transfer = frappe.get_doc(
			{**movement_values("Material Transfer", [row]), **posting_values(add_to_date(now, hours=-1))}
		).insert()
		transfer.submit()
		moved = [receipt, *issues, transfer]

		# Stores clears its last 0.34, though 0.334 a unit is 0.33; the shop takes the 0.34 at 0.334.
		self.assertEqual(entry_values(transfer), {"Stores": Decimal("-0.34"), shop: Decimal("0.34")})
		self.assertEqual(entry_rates(transfer), {"Stores": Decimal("0.334"), shop: Decimal("0.334")})
		self.assertEqual(stock_account_balance(moved), stock_value(self.item))

		# Once an issue is cancelled, the transfer leaves a unit in Stores and moves 0.33 at the same rate.
		issues[0].cancel()
		self.assertEqual(entry_values(transfer), {"Stores": Decimal("-0.33"), shop: Decimal("0.33")})
		self.assertEqual(stock_account_balance(moved), stock_value(self.item))

	def assert_moved_at(self, rate, issue, transfer, vouchers):
		"""The issue and both sides of the transfer move stock at `rate`, and the stock account holds the stock value."""
		self.assertEqual(set(entry_rates(issue).values()), {Decimal(rate)})
		self.assertEqual(set(entry_rates(transfer).values()), {Decimal(rate)})
		self.assertEqual(len(entry_rates(transfer)), 2)
		self.assertEqual(issue.reload().items[0].basic_rate, float(rate))
		self.assertEqual(stock_account_balance(vouchers), stock_value(self.item))

	def test_the_patch_gives_old_outgoing_entries_the_rate_of_their_value(self):
		move(self.item, "Material Receipt", 3, "0.333")
		issue = move(self.item, "Material Issue", 1, 0)
		frappe.db.set_value("Books Stock Ledger Entry", {"voucher_no": issue.name}, "incoming_rate", 99)

		store_outgoing_entry_rates.execute()

		self.assertEqual(entry_rates(issue), {"Stores": Decimal("0.33")})

	def test_receipt_used_by_a_later_issue_cannot_be_cancelled(self):
		now = now_datetime()
		receipt = move(self.item, "Material Receipt", 5, 10, add_to_date(now, hours=-3))
		move(self.item, "Material Issue", 5, 10, add_to_date(now, hours=-2))
		move(self.item, "Material Receipt", 5, 10, add_to_date(now, hours=-1))

		self.assertRaisesRegex(frappe.ValidationError, "Insufficient stock", receipt.cancel)


def move(item, purpose, quantity, rate, date=None):
	warehouse = "t_warehouse" if purpose == "Material Receipt" else "s_warehouse"
	values = movement_values(
		purpose, [{"item_code": item, warehouse: "Stores", "qty": quantity, "basic_rate": rate}]
	)
	movement = frappe.get_doc({**values, **posting_values(date or now_datetime())}).insert()
	movement.submit()
	return movement


def entry_rates(movement):
	"""Map each warehouse to the rate its stock moved at."""
	entries = frappe.get_all(
		"Books Stock Ledger Entry",
		filters={"voucher_type": movement.doctype, "voucher_no": movement.name},
		fields=["warehouse", "incoming_rate"],
	)
	return {entry.warehouse: Decimal(str(entry.incoming_rate)) for entry in entries}


def entry_values(movement):
	"""Map each warehouse to the value its stock moved."""
	entries = frappe.get_all(
		"Books Stock Ledger Entry",
		filters={"voucher_type": movement.doctype, "voucher_no": movement.name},
		fields=["warehouse", "stock_value_difference"],
	)
	return {entry.warehouse: Decimal(str(entry.stock_value_difference)) for entry in entries}


def stock_account_balance(vouchers):
	account = company_value("default_inventory_account")
	entries = frappe.get_all(
		"Books GL Entry",
		filters={
			"account": account,
			"voucher_no": ["in", [voucher.name for voucher in vouchers]],
			"is_cancelled": 0,
		},
		fields=["debit", "credit"],
	)
	return sum((Decimal(str(entry.debit)) - Decimal(str(entry.credit)) for entry in entries), Decimal(0))


def stock_value(item):
	"""The item's stock value in every warehouse, from each one's latest stock ledger entry."""
	values = {}
	for entry in frappe.get_all(
		"Books Stock Ledger Entry",
		filters={"item_code": item},
		fields=["warehouse", "stock_value"],
		order_by="posting_datetime asc, name asc",
	):
		values[entry.warehouse] = Decimal(str(entry.stock_value))
	return sum(values.values(), Decimal(0))


def ledger_entry(movement):
	return frappe.get_last_doc(
		"Books Stock Ledger Entry",
		filters={"voucher_type": movement.doctype, "voucher_no": movement.name},
	)


def fifo_state(qty_after_transaction, stock_value, layers):
	return frappe._dict(
		qty_after_transaction=qty_after_transaction, stock_value=stock_value, stock_queue=json.dumps(layers)
	)


def state_values(state):
	return (
		state["stock_value_difference"],
		state["qty_after_transaction"],
		state["stock_value"],
		json.loads(state["stock_queue"]),
	)
