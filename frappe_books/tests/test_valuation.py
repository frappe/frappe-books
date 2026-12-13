"""FIFO valuation of the stock ledger."""

import json
from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase, UnitTestCase
from frappe.utils import add_to_date, now_datetime

from frappe_books.frappe_books.doctype.books_stock_movement.test_books_stock_movement import (
	movement_values,
)
from frappe_books.inventory.valuation import next_state, same_rate
from frappe_books.patches import store_outgoing_entry_rates
from frappe_books.reports.stock import get_balance_data, get_ledger_data
from frappe_books.tests.accounting import make_account, make_item, unique_name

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

		self.assertEqual(state["value_change"], Decimal("-0.01"))
		self.assertEqual(state["rate"], Decimal("0.012345679"))

	def test_a_rate_read_back_as_the_nearest_float_is_the_same_rate(self):
		# SQLite stores 10,000,000.003333333 as a float, which reads back as ...334.
		self.assertTrue(same_rate(Decimal("10000000.003333333"), 10000000.003333334))
		self.assertFalse(same_rate(Decimal("0.004"), Decimal("0.006")))

	def test_value_is_rounded_half_up_to_the_currency_unit(self):
		self.assertEqual(next_state(None, 3, "3.335", CENT)["value_change"], Decimal("10.01"))
		self.assertEqual(next_state(None, 3, "3.335", Decimal(1))["value_change"], Decimal(10))


class IntegrationTestValuation(IntegrationTestCase):
	def setUp(self):
		income = make_account("Valuation Income", root_type="Income")
		received = make_account("Valuation Received", root_type="Liability")
		self.item = make_item(income.name, received.name, track_item=1).name

	def test_fifo_balances_follow_receipts_and_issues(self):
		move(self.item, "MaterialReceipt", 5, 10)
		move(self.item, "MaterialIssue", 2, 10)

		entries = get_ledger_data({"item": self.item, "ascending": True})

		self.assertEqual(len(entries), 2)
		self.assertEqual(entries[-1]["balance_quantity"], 3)
		self.assertEqual(entries[-1]["balance_value"], Decimal("30.00"))
		self.assertEqual(entries[-1]["valuation_rate"], Decimal("10.00"))

	def test_stock_reports_keep_a_rate_below_a_cent(self):
		# 1000 grams at 0.012345679 each are worth 12.35, or 0.01235 a gram.
		move(self.item, "MaterialReceipt", 1000, "0.012345679")

		ledger = get_ledger_data({"item": self.item})
		balance = get_balance_data({"item": self.item})

		self.assertEqual(ledger[0]["valuation_rate"], Decimal("0.01235"))
		self.assertEqual(balance[0]["valuation_rate"], Decimal("0.01235"))

	def test_transfer_moves_stock_at_the_cost_it_leaves_with(self):
		shop = frappe.get_doc({"doctype": "Books Location", "name": unique_name("Shop")}).insert().name
		move(self.item, "MaterialReceipt", 2, 10)
		move(self.item, "MaterialReceipt", 1, 20)
		row = {"item": self.item, "from_location": "Stores", "to_location": shop, "quantity": 3, "rate": 99}
		transfer = frappe.get_doc(movement_values("MaterialTransfer", [row])).insert()
		transfer.submit()

		values = frappe.get_all(
			"Books Stock Ledger Entry",
			filters={"reference_name": transfer.name},
			fields=["location", "value_change"],
		)
		self.assertEqual(
			{entry.location: Decimal(str(entry.value_change)) for entry in values},
			{"Stores": Decimal("-40"), shop: Decimal("40")},
		)

	def test_backdated_receipt_restates_later_issue(self):
		now = now_datetime()
		move(self.item, "MaterialReceipt", 5, 10, add_to_date(now, hours=-2))
		issue = move(self.item, "MaterialIssue", 3, 10, add_to_date(now, hours=-1))

		move(self.item, "MaterialReceipt", 2, 20, add_to_date(now, hours=-3))

		entry = ledger_entry(issue)
		self.assertEqual(Decimal(str(entry.value_change)), Decimal("-50"))
		self.assertEqual(entry.balance_quantity, 4)
		self.assertEqual(Decimal(str(entry.balance_value)), Decimal("40"))

	def test_cancelled_receipt_restates_later_issue(self):
		now = now_datetime()
		receipt = move(self.item, "MaterialReceipt", 2, 20, add_to_date(now, hours=-3))
		move(self.item, "MaterialReceipt", 5, 10, add_to_date(now, hours=-2))
		issue = move(self.item, "MaterialIssue", 3, 10, add_to_date(now, hours=-1))

		receipt.cancel()

		entry = ledger_entry(issue)
		self.assertEqual(Decimal(str(entry.value_change)), Decimal("-30"))
		self.assertEqual(entry.balance_quantity, 2)
		self.assertEqual(Decimal(str(entry.balance_value)), Decimal("20"))

	def test_backdated_issue_needs_stock_at_its_date_and_after(self):
		now = now_datetime()
		move(self.item, "MaterialReceipt", 5, 10, add_to_date(now, hours=-3))
		move(self.item, "MaterialIssue", 5, 10, add_to_date(now, hours=-1))
		move(self.item, "MaterialReceipt", 5, 10, now)

		for hours in (-4, -2):
			with self.subTest(hours=hours):
				self.assertRaisesRegex(
					frappe.ValidationError,
					"Insufficient stock",
					move,
					self.item,
					"MaterialIssue",
					2,
					10,
					add_to_date(now, hours=hours),
				)
		move(self.item, "MaterialIssue", 5, 10, add_to_date(now, hours=1))

	def test_stock_moves_at_its_unrounded_rate_through_reposts_and_cancels(self):
		now = now_datetime()
		receipt = move(self.item, "MaterialReceipt", 2500, "0.012345679", add_to_date(now, hours=-3))
		issue = move(self.item, "MaterialIssue", 1, 0, add_to_date(now, hours=-2))
		transfer = self._transfer(3, add_to_date(now, hours=-1))
		moved = [receipt, issue, transfer]
		self.assert_moved_at("0.012345679", issue, transfer, moved)

		# A back-dated receipt at 0.02 restates the issue and the transfer, and its cancel undoes that.
		earlier = move(self.item, "MaterialReceipt", 10, "0.02", add_to_date(now, hours=-4))
		self.assert_moved_at("0.02", issue, transfer, [*moved, earlier])
		earlier.cancel()
		self.assert_moved_at("0.012345679", issue, transfer, moved)

	def test_a_new_rate_out_reaches_the_stock_it_moved_though_its_value_stays(self):
		now = now_datetime()
		move(self.item, "MaterialReceipt", 2, "0.006", add_to_date(now, hours=-3))
		transfer = self._transfer(2, add_to_date(now, hours=-1))

		# The transfer now takes the earlier stock at 0.004; its value stays 0.01 either way.
		move(self.item, "MaterialReceipt", 2, "0.004", add_to_date(now, hours=-4))

		self.assertEqual(set(entry_rates(transfer).values()), {Decimal("0.004")})

	def test_an_issue_row_is_worth_what_its_entries_posted(self):
		move(self.item, "MaterialReceipt", 3, "0.334")
		issues = [move(self.item, "MaterialIssue", 1, 0) for _ in range(3)]

		# 1.00 came in, so the last issue clears 0.34, though 0.334 a unit is 0.33.
		self.assertEqual([issue.reload().items[0].amount for issue in issues], [0.33, 0.33, 0.34])

	def test_a_transfer_adds_the_value_its_source_takes_out(self):
		now = now_datetime()
		receipt = move(self.item, "MaterialReceipt", 3, "0.334", add_to_date(now, hours=-4))
		issues = [move(self.item, "MaterialIssue", 1, 0, add_to_date(now, hours=-3)) for _ in range(2)]
		transfer = self._transfer(1, add_to_date(now, hours=-1))
		shop = transfer.items[0].to_location
		moved = [receipt, *issues, transfer]

		# Stores clears its last 0.34, though 0.334 a unit is 0.33; the shop takes the 0.34 at 0.334.
		self.assertEqual(entry_values(transfer), {"Stores": Decimal("-0.34"), shop: Decimal("0.34")})
		self.assertEqual(entry_rates(transfer), {"Stores": Decimal("0.334"), shop: Decimal("0.334")})
		self.assertEqual(stock_account_balance(moved), stock_value(self.item))

		# Once an issue is cancelled, the transfer leaves a unit in Stores and moves 0.33 at the same rate.
		issues[0].cancel()
		self.assertEqual(entry_values(transfer), {"Stores": Decimal("-0.33"), shop: Decimal("0.33")})
		self.assertEqual(stock_account_balance(moved), stock_value(self.item))

	def test_the_patch_gives_old_outgoing_entries_the_rate_of_their_value(self):
		move(self.item, "MaterialReceipt", 3, "0.333")
		issue = move(self.item, "MaterialIssue", 1, 0)
		frappe.db.set_value("Books Stock Ledger Entry", {"reference_name": issue.name}, "rate", 99)

		store_outgoing_entry_rates.execute()

		self.assertEqual(entry_rates(issue), {"Stores": Decimal("0.33")})

	def assert_moved_at(self, rate, issue, transfer, movements):
		"""The issue and both sides of the transfer move stock at `rate`, and the stock account holds the stock value."""
		self.assertEqual(set(entry_rates(issue).values()), {Decimal(rate)})
		self.assertEqual(set(entry_rates(transfer).values()), {Decimal(rate)})
		self.assertEqual(len(entry_rates(transfer)), 2)
		self.assertEqual(issue.reload().items[0].rate, float(rate))
		self.assertEqual(stock_account_balance(movements), stock_value(self.item))

	def _transfer(self, quantity, date):
		shop = frappe.get_doc({"doctype": "Books Location", "name": unique_name("Shop")}).insert().name
		row = {"item": self.item, "from_location": "Stores", "to_location": shop, "quantity": quantity}
		transfer = frappe.get_doc({**movement_values("MaterialTransfer", [row]), "date": date}).insert()
		transfer.submit()
		return transfer

	def test_receipt_used_by_a_later_issue_cannot_be_cancelled(self):
		now = now_datetime()
		receipt = move(self.item, "MaterialReceipt", 5, 10, add_to_date(now, hours=-3))
		move(self.item, "MaterialIssue", 5, 10, add_to_date(now, hours=-2))
		move(self.item, "MaterialReceipt", 5, 10, add_to_date(now, hours=-1))

		self.assertRaisesRegex(frappe.ValidationError, "Insufficient stock", receipt.cancel)


def move(item, movement_type, quantity, rate, date=None):
	location = "to_location" if movement_type == "MaterialReceipt" else "from_location"
	values = movement_values(
		movement_type, [{"item": item, location: "Stores", "quantity": quantity, "rate": rate}]
	)
	movement = frappe.get_doc({**values, "date": date or now_datetime()}).insert()
	movement.submit()
	return movement


def entry_rates(movement):
	"""Map each location to the rate its stock moved at."""
	entries = frappe.get_all(
		"Books Stock Ledger Entry",
		filters={"reference_type": movement.doctype, "reference_name": movement.name},
		fields=["location", "rate"],
	)
	return {entry.location: Decimal(str(entry.rate)) for entry in entries}


def entry_values(movement):
	"""Map each location to the value its stock moved."""
	entries = frappe.get_all(
		"Books Stock Ledger Entry",
		filters={"reference_type": movement.doctype, "reference_name": movement.name},
		fields=["location", "value_change"],
	)
	return {entry.location: Decimal(str(entry.value_change)) for entry in entries}


def stock_account_balance(movements):
	"""What the movements posted to the stock account, their cancels included."""
	entries = frappe.get_all(
		"Books Ledger Entry",
		filters={
			"account": frappe.db.get_single_value("Books Inventory Settings", "stock_in_hand"),
			"voucher_no": ["in", [movement.name for movement in movements]],
		},
		fields=["debit", "credit"],
	)
	return sum((Decimal(str(entry.debit)) - Decimal(str(entry.credit)) for entry in entries), Decimal(0))


def stock_value(item):
	"""The item's stock value in every location, from each one's latest stock ledger entry."""
	values = {}
	for entry in frappe.get_all(
		"Books Stock Ledger Entry",
		filters={"item": item},
		fields=["location", "balance_value"],
		order_by="date asc, name asc",
	):
		values[entry.location] = Decimal(str(entry.balance_value))
	return sum(values.values(), Decimal(0))


def ledger_entry(movement):
	return frappe.get_last_doc(
		"Books Stock Ledger Entry",
		filters={"reference_type": movement.doctype, "reference_name": movement.name},
	)


def fifo_state(balance_quantity, balance_value, layers):
	return frappe._dict(
		balance_quantity=balance_quantity, balance_value=balance_value, stock_queue=json.dumps(layers)
	)


def state_values(state):
	return (
		state["value_change"],
		state["balance_quantity"],
		state["balance_value"],
		json.loads(state["stock_queue"]),
	)
