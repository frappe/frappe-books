from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, now_datetime, nowdate

from frappe_books.accounting.returns import map_return
from frappe_books.commerce.loyalty import expire_programs_and_points, get_available_points
from frappe_books.tests.accounting import (
	foreign_currency,
	ledger_entries,
	make_account,
	make_invoice,
	make_item,
	make_party,
	root_group,
	unique_name,
)


class IntegrationTestLoyalty(IntegrationTestCase):
	def setUp(self):
		self.receivable = make_account("Commerce Receivable", account_type="Receivable")
		self.income = make_account("Commerce Sales", root_type="Income", account_type="Income Account")
		self.expense = make_account("Commerce Expense", root_type="Expense", account_type="Expense Account")
		frappe.db.set_single_value("Books Accounting Settings", "discount_account", self.expense.name)
		self.party = make_party(self.receivable.name)
		self.item = make_item(self.income.name, self.expense.name)

	def test_loyalty_earning_redemption_and_cancel(self):
		program = self._loyalty_program()
		invoice = make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			loyalty_program=program.name,
		)
		invoice.submit()
		self.assertEqual(frappe.db.get_value("Books Party", self.party.name, "loyalty_points"), 180)

		redemption = make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			loyalty_program=program.name,
			redeem_loyalty_points=1,
			loyalty_points=20,
		)
		self.assertEqual(Decimal(str(redemption.grand_total)), Decimal("170"))
		self.assertEqual(Decimal(str(redemption.as_dict().loyalty_points_amount)), Decimal("10"))
		redemption.submit()
		# 180 less the 20 redeemed, plus the 170 the rest of the sale earns.
		self.assertEqual(frappe.db.get_value("Books Party", self.party.name, "loyalty_points"), 330)
		entries = ledger_entries(redemption.doctype, redemption.name)
		# The row posts its 180 net of its discount.
		self.assertEqual(sum(Decimal(str(row.debit or 0)) for row in entries), Decimal("180"))
		self.assertEqual(sum(Decimal(str(row.credit or 0)) for row in entries), Decimal("180"))
		redemption.cancel()
		self.assertEqual(frappe.db.get_value("Books Party", self.party.name, "loyalty_points"), 180)

	def test_a_sale_that_redeems_points_earns_on_what_is_left_to_pay(self):
		program = self._loyalty_program(
			collection_rules=[{"tier_name": "Base", "collection_factor": 0.1, "minimum_total_spent": 0}]
		)
		self._loyalty_invoice(program).submit()

		redemption = self._loyalty_invoice(program, redeem_loyalty_points=1, loyalty_points=10).submit()

		entries = frappe.get_all(
			"Books Loyalty Point Entry", filters={"invoice": redemption.name}, pluck="loyalty_points"
		)
		# 180 less the 5.00 the points pay, at 0.1 a point per unit.
		self.assertEqual(sorted(entries), [-10, 18])
		self.assertEqual(self._points(), 26)

	def test_a_return_leaves_the_points_that_what_is_still_paid_earns(self):
		program = self._loyalty_program(conversion_factor=30)
		self._loyalty_invoice(program).submit()
		redemption = self._loyalty_invoice(
			program, items=[self._row(quantity=10)], redeem_loyalty_points=1, loyalty_points=1
		).submit()

		credit_note = map_return(redemption.doctype, redemption.name)
		credit_note.items[0].quantity = -4
		credit_note.insert().submit()

		# The 30 still paid of the 70 keep 30 of the 70 points, as the return gives back no redeemed point.
		entries = frappe.get_all(
			"Books Loyalty Point Entry", filters={"invoice": credit_note.name}, pluck="loyalty_points"
		)
		self.assertEqual((credit_note.loyalty_points, entries), (0, [-40]))

	def test_expiry_job_disables_program_and_expires_points(self):
		program = self._loyalty_program()
		frappe.db.set_value(
			"Books Loyalty Program",
			program.name,
			{"from_date": add_days(nowdate(), -2), "to_date": add_days(nowdate(), -1)},
		)
		frappe.get_doc(
			{
				"doctype": "Books Loyalty Point Entry",
				"loyalty_program": program.name,
				"customer": self.party.name,
				"invoice": self._submitted_invoice().name,
				"loyalty_points": 50,
				"purchase_amount": 50,
				"posting_date": add_days(nowdate(), -2),
				"expiry_date": add_days(nowdate(), -1),
			}
		).insert()
		frappe.db.set_value("Books Party", self.party.name, "loyalty_points", 50)

		expire_programs_and_points()

		self.assertEqual(program.db_get("is_enabled"), 0)
		self.assertEqual(program.db_get("status"), "Expired")
		self.assertEqual(frappe.db.get_value("Books Party", self.party.name, "loyalty_points"), 0)

	def test_points_expire_only_when_the_program_sets_an_expiry(self):
		for expiry_duration, available in ((None, 180), (1, 0)):
			with self.subTest(expiry_duration=expiry_duration):
				program = self._loyalty_program(
					from_date=add_days(nowdate(), -5), expiry_duration=expiry_duration
				)
				make_invoice(
					"Books Sales Invoice",
					self.party.name,
					self.receivable.name,
					self.item.name,
					self.income.name,
					date=add_days(now_datetime(), -2),
					loyalty_program=program.name,
				).submit()

				self.assertEqual(get_available_points(self.party.name, program.name), available)

	def test_a_foreign_currency_sale_earns_and_redeems_in_the_company_currency(self):
		loyalty_expense = make_account("Loyalty Expense", root_type="Expense").name
		program = self._loyalty_program(expense_account=loyalty_expense)
		self.party.db_set("currency", foreign_currency())
		# 2 x 100 less 10% is 180, 1,800 in the company currency.
		self._loyalty_invoice(program, exchange_rate=10).submit()
		self.assertEqual(get_available_points(self.party.name, program.name), 1800)

		# 20 points at 0.5 are worth 10 in the company currency, 1 in the invoice's.
		redemption = self._loyalty_invoice(
			program, exchange_rate=10, redeem_loyalty_points=1, loyalty_points=20
		).submit()
		self.assertEqual(Decimal(str(redemption.grand_total)), Decimal("179"))
		entries = ledger_entries(redemption.doctype, redemption.name)
		self.assertEqual([row.debit for row in entries if row.account == loyalty_expense], [10])

	def test_status_follows_the_server_rules(self):
		for values, status in (
			({"is_enabled": 0}, "Disabled"),
			({"to_date": nowdate()}, "Active"),
			({"from_date": add_days(nowdate(), -2), "to_date": add_days(nowdate(), -1)}, "Expired"),
		):
			with self.subTest(status=status):
				self.assertEqual(self._loyalty_program(**values).status, status)

	def test_usage_says_what_books_says_at_its_fields(self):
		with self.assertRaises(frappe.ValidationError) as raised:
			self._loyalty_program(maximum_use=-1)
		self.assertEqual(str(raised.exception), "Maximum use cannot be negative")

	def test_maximum_use_cannot_go_below_the_uses(self):
		program = self._loyalty_program(maximum_use=2)
		self._loyalty_invoice(program).submit()
		for _redemption in range(2):
			self._loyalty_invoice(program, redeem_loyalty_points=1, loyalty_points=10).submit()

		program.reload().maximum_use = 1
		self.assertRaisesRegex(
			frappe.ValidationError, "Used count cannot exceed maximum use limit", program.save
		)

	def test_a_save_counts_the_redemptions_whatever_it_is_sent(self):
		program = self._loyalty_program(used=5)
		self.assertEqual(program.used, 0)
		self._loyalty_invoice(program).submit()
		self._loyalty_invoice(program, redeem_loyalty_points=1, loyalty_points=10).submit()

		program.reload()
		program.used = 0
		program.save()

		self.assertEqual(program.db_get("used"), 1)

	def test_status_is_maxed_at_the_use_limit(self):
		program = self._loyalty_program(maximum_use=1)
		self._loyalty_invoice(program).submit()
		redemption = self._loyalty_invoice(program, redeem_loyalty_points=1, loyalty_points=10).submit()
		self.assertEqual(program.db_get("status"), "Maxed")

		redemption.cancel()
		self.assertEqual(program.db_get("status"), "Active")

	def test_a_program_at_its_use_limit_keeps_earning(self):
		program = self._loyalty_program(maximum_use=1)
		self._loyalty_invoice(program).submit()
		self._loyalty_invoice(program, redeem_loyalty_points=1, loyalty_points=10).submit()
		self.assertEqual(program.db_get("is_enabled"), 1)

		sale = self._loyalty_invoice(program).submit()
		earned = frappe.db.get_value("Books Loyalty Point Entry", {"invoice": sale.name}, "loyalty_points")
		self.assertEqual(earned, 180)

	def test_inactive_program_only_blocks_redemption(self):
		program = self._loyalty_program()
		program.db_set("is_enabled", 0)
		invoice = self._loyalty_invoice(program).submit()
		self.assertEqual(invoice.db_get("docstatus"), 1)
		self.assertEqual(get_available_points(self.party.name, program.name), 0)

		with self.assertRaisesRegex(frappe.ValidationError, "is disabled"):
			self._loyalty_invoice(program, redeem_loyalty_points=1, loyalty_points=10)

	def test_points_to_redeem_cannot_be_negative(self):
		program = self._loyalty_program()
		self._loyalty_invoice(program).submit()

		with self.assertRaisesRegex(frappe.ValidationError, "Loyalty points cannot be negative"):
			self._loyalty_invoice(program, redeem_loyalty_points=1, loyalty_points=-5)

	def test_redeeming_needs_points(self):
		program = self._loyalty_program()
		self._loyalty_invoice(program).submit()

		with self.assertRaisesRegex(frappe.ValidationError, "Enter the loyalty points to redeem"):
			self._loyalty_invoice(program, redeem_loyalty_points=1, loyalty_points=0)

	def test_redemption_is_capped_by_the_total_before_redemption(self):
		program = self._loyalty_program()
		self._loyalty_invoice(program).submit()
		self._loyalty_invoice(program).submit()

		redemption = self._loyalty_invoice(program, redeem_loyalty_points=1, loyalty_points=240)
		self.assertEqual(Decimal(str(redemption.grand_total)), Decimal("60"))

	def test_cancel_does_not_enable_a_disabled_program(self):
		program = self._loyalty_program(maximum_use=1)
		self._loyalty_invoice(program).submit()
		redemption = self._loyalty_invoice(program, redeem_loyalty_points=1, loyalty_points=10).submit()
		program.reload().is_enabled = 0
		program.save()

		redemption.cancel()
		self.assertEqual(program.db_get("used"), 0)
		self.assertEqual(program.db_get("is_enabled"), 0)

	def test_redemption_uses_the_soonest_expiring_points_first(self):
		invoice = self._submitted_invoice()
		program = self._loyalty_program()
		for points, days in ((100, 5), (50, 60)):
			self._point_entry(program, invoice, points, add_days(nowdate(), days))
		self._loyalty_invoice(program, redeem_loyalty_points=1, loyalty_points=120).submit()

		# 30 of the 50 left, and the 120 the sale earns on its 120 left to pay.
		self.assertEqual(get_available_points(self.party.name, program.name), 150)
		later = add_days(nowdate(), 10)
		self.assertEqual(get_available_points(self.party.name, program.name, on_date=later), 150)

	def test_return_cannot_take_back_points_already_redeemed(self):
		program = self._loyalty_program()
		invoice = self._loyalty_invoice(program).submit()
		self._loyalty_invoice(program, redeem_loyalty_points=1, loyalty_points=180).submit()
		credit_note = map_return(invoice.doctype, invoice.name).insert()

		with self.assertRaisesRegex(frappe.ValidationError, "already redeemed"):
			credit_note.submit()

	def test_returning_a_redemption_gives_the_points_back(self):
		program = self._loyalty_program()
		self._loyalty_invoice(program).submit()
		redemption = self._loyalty_invoice(program, redeem_loyalty_points=1, loyalty_points=40).submit()
		# 180 less the 40 redeemed, plus the 160 the rest of the sale earns.
		self.assertEqual(self._points(), 300)

		partial = map_return(redemption.doctype, redemption.name)
		partial.items[0].quantity = -1
		partial.insert().submit()
		self.assertEqual((partial.loyalty_points, partial.grand_total), (-20, -80))
		# Half the redeemed points back, half the earned ones taken back.
		self.assertEqual(self._points(), 240)
		entries = ledger_entries(partial.doctype, partial.name)
		self.assertEqual(sum(row.debit for row in entries), sum(row.credit for row in entries))

		rest = map_return(redemption.doctype, redemption.name).insert().submit()
		self.assertEqual(rest.loyalty_points, -20)
		self.assertEqual(self._points(), 180)

		rest.cancel()
		self.assertEqual(self._points(), 240)
		self.assertEqual(program.db_get("used"), 1)

	def test_returns_in_parts_take_back_all_the_earned_points(self):
		program = self._loyalty_program(
			collection_rules=[{"tier_name": "Base", "collection_factor": 0.34, "minimum_total_spent": 0}]
		)
		sale = self._loyalty_invoice(program, items=[self._row(quantity=3)]).submit()

		returns = [self._return_one(sale) for _part in range(3)]

		# 30 at 0.34 a unit earns 10 points.
		taken_back = frappe.get_all(
			"Books Loyalty Point Entry",
			filters={"invoice": ["in", [row.name for row in returns]]},
			pluck="loyalty_points",
		)
		self.assertEqual(sum(taken_back), -10)

	def test_returns_in_parts_give_back_all_the_redeemed_points(self):
		program = self._loyalty_program()
		self._loyalty_invoice(program).submit()
		redemption = self._loyalty_invoice(
			program, items=[self._row(quantity=3)], redeem_loyalty_points=1, loyalty_points=10
		).submit()

		returns = [self._return_one(redemption) for _part in range(3)]

		self.assertEqual([row.loyalty_points for row in returns], [-3, -3, -4])
		self.assertEqual(sum(row.outstanding_amount for row in returns), -25)

	def test_a_return_gives_back_no_more_points_than_its_credit_pays_for(self):
		program = self._loyalty_program(conversion_factor=15)
		self._loyalty_invoice(program).submit()
		redemption = self._loyalty_invoice(
			program, items=[self._row(quantity=2)], redeem_loyalty_points=1, loyalty_points=1
		).submit()

		# The point pays 15, more than one unit's 10, so that return refunds 10 of the 5 paid.
		self.assertRaisesRegex(
			frappe.ValidationError, "cannot exceed its value", self._return_one, redemption
		)
		credit_note = map_return(redemption.doctype, redemption.name).insert().submit()
		self.assertEqual((credit_note.loyalty_points, credit_note.outstanding_amount), (-1, -5))

	def test_a_part_return_gives_back_its_exact_share_of_the_points(self):
		program = self._loyalty_program(conversion_factor=1)
		self._loyalty_invoice(program).submit()
		redemption = self._loyalty_invoice(
			program, items=[self._row(quantity=3, rate=1)], redeem_loyalty_points=1, loyalty_points=3
		).submit()

		self.assertEqual(self._return_one(redemption).loyalty_points, -1)

	def test_returns_with_points_cancel_latest_first(self):
		program = self._loyalty_program()
		self._loyalty_invoice(program).submit()
		redemption = self._loyalty_invoice(
			program, items=[self._row(quantity=3)], redeem_loyalty_points=1, loyalty_points=10
		).submit()
		points = self._points()
		returns = [self._return_one(redemption) for _part in range(3)]

		self.assertRaisesRegex(frappe.ValidationError, "Cancel the later returns", returns[0].cancel)
		for credit_note in reversed(returns):
			credit_note.reload().cancel()
		self.assertEqual(self._points(), points)

	def test_invoice_takes_the_customers_program(self):
		other = self._loyalty_program()
		program = self._loyalty_program()
		invoice = make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			loyalty_program=other.name,
		)
		self.assertEqual(invoice.loyalty_program, program.name)

		self.party.db_set("loyalty_program", None)
		invoice.save()
		self.assertIsNone(invoice.loyalty_program)

	def _row(self, quantity, rate=10):
		return {"item": self.item.name, "account": self.income.name, "rate": rate, "quantity": quantity}

	def _return_one(self, invoice):
		"""Submit a return of one unit of the invoice's row."""
		credit_note = map_return(invoice.doctype, invoice.name)
		credit_note.items[0].quantity = -1
		return credit_note.insert().submit()

	def _points(self):
		return frappe.db.get_value("Books Party", self.party.name, "loyalty_points")

	def _loyalty_invoice(self, program, **values):
		return make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			loyalty_program=program.name,
			**values,
		)

	def test_tier_follows_the_customers_total_spend(self):
		rules = [
			{"tier_name": "Silver", "collection_factor": 1, "minimum_total_spent": 0},
			{"tier_name": "Gold", "collection_factor": 2, "minimum_total_spent": 300},
		]
		program = self._loyalty_program(collection_rules=rules)
		first = self._loyalty_invoice(program).submit()
		second = self._loyalty_invoice(program).submit()

		# As ERPNext: 180 spent is Silver, 180 + 180 reaches Gold.
		entries = frappe.get_all(
			"Books Loyalty Point Entry",
			filters={"invoice": ["in", [first.name, second.name]]},
			fields=["loyalty_program_tier", "loyalty_points"],
			order_by="creation",
		)
		self.assertEqual([tuple(row.values()) for row in entries], [("Silver", 180), ("Gold", 360)])

	def test_lowest_tier_starts_at_zero(self):
		rules = [{"tier_name": "Gold", "collection_factor": 1, "minimum_total_spent": 100}]

		self.assertRaisesRegex(
			frappe.ValidationError, "minimum spend of 0", self._loyalty_program, collection_rules=rules
		)

	def test_a_program_saved_before_the_lowest_tier_rule_can_still_be_disabled(self):
		program = self._loyalty_program()
		frappe.db.set_value(
			"Books Collection Rules Items", program.collection_rules[0].name, "minimum_total_spent", 100
		)
		program.reload()

		program.is_enabled = 0
		program.save()

		program.collection_rules[0].minimum_total_spent = 50
		self.assertRaisesRegex(frappe.ValidationError, "minimum spend of 0", program.save)

	def test_expense_account_is_an_expense_ledger(self):
		for account, message in (
			(root_group("Expense"), "group account"),
			(self.income.name, "of type Expense"),
		):
			with self.subTest(account=account):
				self.assertRaisesRegex(
					frappe.ValidationError, message, self._loyalty_program, expense_account=account
				)

	def _point_entry(self, program, invoice, points, expiry_date):
		frappe.get_doc(
			{
				"doctype": "Books Loyalty Point Entry",
				"loyalty_program": program.name,
				"customer": self.party.name,
				"invoice": invoice.name,
				"loyalty_points": points,
				"purchase_amount": points,
				"posting_date": nowdate(),
				"expiry_date": expiry_date,
			}
		).insert()

	def _loyalty_program(self, **values):
		"""Make a program and give it to the test customer."""
		program = frappe.get_doc(
			{
				"doctype": "Books Loyalty Program",
				"name": unique_name("Rewards"),
				"from_date": add_days(nowdate(), -1),
				"to_date": add_days(nowdate(), 30),
				"conversion_factor": 0.5,
				"expiry_duration": 30,
				"expense_account": self.expense.name,
				"collection_rules": [{"tier_name": "Base", "collection_factor": 1, "minimum_total_spent": 0}],
				**values,
			}
		).insert()
		self.party.db_set("loyalty_program", program.name)
		return program

	def _submitted_invoice(self):
		invoice = make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
		)
		invoice.submit()
		return invoice
