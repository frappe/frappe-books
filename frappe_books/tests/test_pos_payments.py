import frappe
from frappe.api.v2 import run_doc_method
from frappe.client import get_list
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, now_datetime, set_request

from frappe_books.commerce.pos import open_shift_name, transacted_amounts
from frappe_books.dates import posting_datetime
from frappe_books.frappe_books.doctype.books_pos_closing_entry.test_books_pos_closing_entry import (
	cash_amounts,
	close_shift,
)
from frappe_books.frappe_books.doctype.books_pos_opening_entry.test_books_pos_opening_entry import (
	make_profile,
	open_shift,
	start_pos_shift,
)
from frappe_books.frappe_books.doctype.books_sales_invoice.books_sales_invoice import (
	make_payment,
	pay_pos_invoice,
)
from frappe_books.returns import map_return
from frappe_books.tests.accounting import (
	ensure_user,
	make_account,
	make_customer,
	make_invoice,
	make_item,
	make_mode_of_payment,
	set_company_value,
	set_mode_of_payment_account,
)


class IntegrationTestPosPayments(IntegrationTestCase):
	def setUp(self):
		start_pos_shift()
		self.counter = frappe.db.get_single_value("Books POS Settings", "cash_account")
		self.receivable = make_account("POS Receivable", account_type="Receivable")
		self.income = make_account("POS Income", root_type="Income", account_type="Income Account")
		expense = make_account("POS Expense", root_type="Expense", account_type="Expense Account")
		set_company_value("default_discount_account", expense.name)
		self.item = make_item(self.income.name, expense.name)
		self.party = make_customer(self.receivable.name)
		# Test sites skip the setup wizard that gives the Bank mode its account.
		set_mode_of_payment_account("Bank", make_account("POS Bank", account_type="Bank").name)

	def test_payment_for_a_pos_invoice_defaults_to_the_counter(self):
		invoice = self.make_pos_invoice()
		invoice.submit()

		payment = make_payment(invoice.name)

		self.assertEqual(payment.paid_to, self.counter)
		payment.insert().submit()
		self.assertEqual(invoice.reload().outstanding_amount, 0)

	def test_pos_cash_must_go_through_the_counter(self):
		invoice = self.make_pos_invoice()
		invoice.submit()
		payment = make_payment(invoice.name)
		payment.paid_to = make_account("Other Cash", account_type="Cash").name

		self.assertRaisesRegex(frappe.ValidationError, "counter cash account", payment.insert)

	def test_submit_pays_the_tendered_cash_and_keeps_the_change(self):
		invoice = self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 200}])

		invoice.submit()

		payment = frappe.get_doc("Books Payment Entry", counter_payments(invoice)[0])
		self.assertEqual((payment.paid_amount, payment.paid_to), (180, self.counter))
		self.assertEqual((invoice.outstanding_amount, invoice.reload().status), (0, "Paid"))

	def test_a_cashier_lists_the_payments_a_paid_sale_made(self):
		invoice = self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 200}])
		invoice.submit()

		# The query the POS runs after checkout to toast each payment.
		with self.set_user(ensure_user("pos-cashier@example.com", "Books User")):
			rows = get_list(
				"Books Payment Entry Reference",
				parent="Books Payment Entry",
				fields=["parent"],
				filters=[
					["reference_doctype", "=", "Books Sales Invoice"],
					["reference_name", "=", invoice.name],
				],
				order_by="creation asc",
				limit_page_length=0,
			)

		self.assertEqual(len(rows), 1)
		self.assertEqual([row.parent for row in rows], counter_payments(invoice))

	def test_a_submit_of_the_client_copy_pays_the_tendered_rows(self):
		invoice = self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 200}])
		set_request(method="POST", path="/api/v2/method/run_doc_method")

		run_doc_method("submit", invoice.as_dict(convert_dates_to_str=True))

		invoice.reload()
		self.assertEqual((invoice.outstanding_amount, invoice.status), (0, "Paid"))

	def test_failed_payment_fails_the_submit(self):
		card = make_mode_of_payment("Card", account=make_account("Card Clearing", account_type="Bank").name)
		# A card payment's account must be a bank or cash account, which this is not.
		card.accounts[0].db_set("default_account", self.income.name)
		invoice = self.make_pos_invoice(
			payments=[{"mode_of_payment": card.name, "amount": 180, "reference_no": "R1"}]
		)

		# Raised inside the submit, so the request rolls the sale back with the payment.
		self.assertRaises(frappe.ValidationError, invoice.submit)

	def test_a_tendered_payment_needs_what_its_method_asks_for(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Please enter a reference number."):
			self.make_pos_invoice(payments=[{"mode_of_payment": "Bank", "amount": 180}])

		card = make_mode_of_payment("Card", account=make_account("Card Clearing", account_type="Bank").name)
		card.db_set("requires_clearance_date", 1)
		with self.assertRaisesRegex(frappe.ValidationError, "Please select a clearance date."):
			self.make_pos_invoice(
				payments=[{"mode_of_payment": card.name, "amount": 180, "reference_no": "R1"}]
			)

	def test_a_tendered_amount_must_be_above_zero(self):
		invoice = self.make_pos_invoice()
		invoice.append("payments", {"mode_of_payment": "Cash", "amount": -5})

		self.assertRaisesRegex(
			frappe.ValidationError, "Please enter an amount greater than zero.", invoice.save
		)

	def test_non_cash_cannot_pay_more_than_is_due(self):
		invoice = self.make_pos_invoice()
		invoice.append("payments", {"mode_of_payment": "Bank", "amount": 200, "reference_no": "R1"})

		self.assertRaisesRegex(frappe.ValidationError, "cannot exceed the outstanding", invoice.save)

	def test_split_tenders_make_a_payment_each_and_count_per_mode(self):
		invoice = self.make_pos_invoice(
			payments=[
				{"mode_of_payment": "Cash", "amount": 100},
				{"mode_of_payment": "Bank", "amount": 100, "reference_no": "R1"},
			]
		)

		invoice.submit()

		payments = [frappe.get_doc("Books Payment Entry", name) for name in counter_payments(invoice)]
		# The non-cash tender pays first, so the cash one gives the change.
		self.assertEqual(
			sorted((payment.mode_of_payment, payment.paid_amount) for payment in payments),
			[("Bank", 100), ("Cash", 80)],
		)
		self.assertEqual(invoice.reload().status, "Paid")
		sold_at = posting_datetime(invoice.posting_date, invoice.posting_time)
		self.assertEqual(
			transacted_amounts(sold_at, now_datetime(), frappe.session.user), {"Bank": 100, "Cash": 80}
		)

	def test_tenders_are_rounded_to_the_currency_before_they_are_split(self):
		invoice = self.make_pos_invoice(
			payments=[
				{"mode_of_payment": "Bank", "amount": 179.995, "reference_no": "R1"},
				{"mode_of_payment": "Cash", "amount": 0.01},
			]
		)

		invoice.submit()

		amounts = [
			frappe.db.get_value("Books Payment Entry", name, "paid_amount")
			for name in counter_payments(invoice)
		]
		self.assertEqual(amounts, [180])
		self.assertEqual(invoice.reload().status, "Paid")

	def test_split_tenders_that_pay_in_full_need_no_partial_payments(self):
		frappe.db.set_single_value("Books Accounting Settings", "enable_partial_payment", 0)
		paid = self.make_pos_invoice(
			payments=[
				{"mode_of_payment": "Bank", "amount": 80, "reference_no": "R1"},
				{"mode_of_payment": "Cash", "amount": 100},
			]
		)
		short = self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 100}])

		paid.submit()

		self.assertEqual(paid.reload().outstanding_amount, 0)
		self.assertRaisesRegex(frappe.ValidationError, "Enable partial payments", short.submit)

	def test_non_cash_tenders_together_cannot_pay_more_than_is_due(self):
		invoice = self.make_pos_invoice()
		invoice.append("payments", {"mode_of_payment": "Bank", "amount": 100, "reference_no": "R1"})
		invoice.append("payments", {"mode_of_payment": "Bank", "amount": 100, "reference_no": "R2"})

		self.assertRaisesRegex(frappe.ValidationError, "cannot exceed the outstanding", invoice.save)

	def test_a_submitted_sale_is_paid_by_split_tenders(self):
		invoice = self.make_pos_invoice()
		invoice.submit()

		frappe.db.set_single_value("Books Accounting Settings", "enable_partial_payment", 1)
		names = pay_pos_invoice(
			invoice.name,
			[
				{"mode_of_payment": "Cash", "amount": 100},
				{"mode_of_payment": "Bank", "amount": 50, "reference_no": "R1"},
			],
		)

		amounts = [frappe.db.get_value("Books Payment Entry", name, "paid_amount") for name in names]
		self.assertEqual(sorted(amounts), [50, 100])
		self.assertEqual(invoice.reload().outstanding_amount, 30)

	def test_only_pos_invoices_take_counter_payments(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Only POS invoices"):
			make_invoice(
				"Books Sales Invoice",
				self.party.name,
				self.receivable.name,
				self.item.name,
				self.income.name,
				payments=[{"mode_of_payment": "Cash", "amount": 180}],
			)

	def test_submitted_pos_invoice_is_paid_at_the_counter(self):
		card = make_mode_of_payment("Card", account=make_account("Card Clearing", account_type="Bank").name)
		invoice = self.make_pos_invoice()
		invoice.submit()

		names = pay_pos_invoice(
			invoice.name, [{"mode_of_payment": card.name, "amount": 180, "reference_no": "R1"}]
		)

		payment = frappe.get_doc("Books Payment Entry", names[0])
		self.assertEqual((payment.paid_to, payment.reference_no), (card.accounts[0].default_account, "R1"))
		self.assertEqual(invoice.reload().outstanding_amount, 0)

	def test_refund_is_paid_from_the_counter(self):
		invoice = self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 180}])
		invoice.submit()
		refund = map_return(invoice.doctype, invoice.name)
		refund.append("payments", {"mode_of_payment": "Cash", "amount": 180})

		refund.insert().submit()

		payment = frappe.get_doc("Books Payment Entry", counter_payments(refund)[0])
		self.assertEqual((payment.payment_type, payment.paid_from), ("Pay", self.counter))
		sold_at = posting_datetime(invoice.posting_date, invoice.posting_time)
		self.assertEqual(transacted_amounts(sold_at, now_datetime(), frappe.session.user), {"Cash": 0})

	def test_a_refund_cannot_pay_back_more_than_is_due(self):
		invoice = self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 180}])
		invoice.submit()
		refund = map_return(invoice.doctype, invoice.name)
		refund.append("payments", {"mode_of_payment": "Cash", "amount": 200})

		self.assertRaisesRegex(frappe.ValidationError, "Refund amount cannot exceed", refund.insert)
		refund.payments = []
		refund.insert().submit()
		with self.assertRaisesRegex(frappe.ValidationError, "Refund amount cannot exceed"):
			pay_pos_invoice(refund.name, [{"mode_of_payment": "Cash", "amount": 200}])

	def test_a_return_submitted_without_refund_is_refunded_later(self):
		invoice = self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 180}])
		invoice.submit()
		refund = map_return(invoice.doctype, invoice.name).insert()
		refund.submit()
		self.assertEqual(refund.outstanding_amount, -180)

		names = pay_pos_invoice(refund.name, [{"mode_of_payment": "Cash", "amount": 180}])

		payment = frappe.get_doc("Books Payment Entry", names[0])
		self.assertEqual((payment.payment_type, payment.paid_from), ("Pay", self.counter))
		self.assertEqual(refund.reload().outstanding_amount, 0)

	def test_pos_cash_without_a_shift_goes_to_the_methods_account(self):
		invoice = self.make_pos_invoice()
		invoice.submit()
		drawer = self.close_the_shift(0)

		payment = make_payment(invoice.name)

		self.assertEqual(payment.paid_to, drawer)
		payment.paid_to = self.counter
		self.assertRaisesRegex(frappe.ValidationError, "Only cash for POS invoices", payment.insert)

	def test_a_refund_without_a_shift_comes_from_the_methods_account(self):
		invoice = self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 180}])
		invoice.submit()
		drawer = self.close_the_shift(180)
		refund = map_return(invoice.doctype, invoice.name)
		refund.append("payments", {"mode_of_payment": "Cash", "amount": 180})

		refund.insert().submit()

		payment = frappe.get_doc("Books Payment Entry", counter_payments(refund)[0])
		self.assertEqual((payment.payment_type, payment.paid_from), ("Pay", drawer))

	def test_a_refund_by_a_bank_tender_needs_no_shift_or_default_payment_account(self):
		invoice = self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 180}])
		invoice.submit()
		self.close_the_shift(180)
		set_mode_of_payment_account("Cash", None)
		refund = map_return(invoice.doctype, invoice.name)
		refund.append("payments", {"mode_of_payment": "Bank", "amount": 180, "reference_no": "R1"})

		refund.insert().submit()

		payment = frappe.get_doc("Books Payment Entry", counter_payments(refund)[0])
		self.assertEqual((payment.mode_of_payment, payment.paid_amount), ("Bank", 180))
		self.assertEqual(refund.reload().outstanding_amount, 0)

	def test_paying_a_sale_at_the_counter_needs_an_open_shift(self):
		invoice = self.make_pos_invoice()
		invoice.submit()
		self.close_the_shift(0)

		with self.assertRaisesRegex(frappe.ValidationError, "Open a POS shift"):
			pay_pos_invoice(invoice.name, [{"mode_of_payment": "Cash", "amount": 180}])

	def test_a_cashier_sells_and_refunds_at_the_counter_but_cannot_cancel_or_pay(self):
		with self.set_user(self.make_cashier()):
			invoice = self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 180}])
			invoice.submit()
			self.assertRaises(frappe.PermissionError, invoice.cancel)
			self.assertRaises(frappe.PermissionError, make_payment, invoice.name)
			refund = map_return(invoice.doctype, invoice.name)
			refund.append("payments", {"mode_of_payment": "Cash", "amount": 180})
			refund.insert().submit()

		self.assertEqual(len(counter_payments(invoice)), 1)
		self.assertEqual(len(counter_payments(refund)), 1)

	def test_a_cashier_sells_and_takes_returns_only_through_the_pos(self):
		credit_sale = make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			make_auto_payment=0,
		)
		credit_sale.submit()
		message = "only through the Point of Sale"

		with self.set_user(self.make_cashier()):
			self.assertRaisesRegex(
				frappe.PermissionError,
				message,
				make_invoice,
				"Books Sales Invoice",
				self.party.name,
				self.receivable.name,
				self.item.name,
				self.income.name,
			)
			refund = map_return(credit_sale.doctype, credit_sale.name)
			# A return is a POS sale only when its original is.
			refund.is_pos = 1
			self.assertRaisesRegex(frappe.PermissionError, message, refund.insert)

	def test_a_cashier_reads_only_the_payments_of_their_own_sales(self):
		cashier = self.make_cashier()
		invoice = self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 180}])
		invoice.submit()
		with self.set_user(cashier):
			own = self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 180}])
			own.submit()

		readable = frappe.get_list("Books Payment Entry", user=cashier, pluck="name")
		self.assertIn(counter_payments(own)[0], readable)
		self.assertNotIn(counter_payments(invoice)[0], readable)

	def test_closing_shift_reconciles_counter_payments(self):
		shift = frappe.get_doc("Books POS Opening Entry", open_shift_name())
		self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 200}]).submit()

		closing = close_shift(shift, 180)

		self.assertEqual(cash_amounts(closing).difference, 0)
		self.assertEqual(account_balance(self.counter), 0)

	def test_a_pos_sale_keeps_the_profile_it_was_sold_with(self):
		profile = make_profile(allow_rate_change=1, allow_discount_change=1)
		shift = open_shift_name()
		frappe.db.set_value("Books POS Opening Entry", shift, "pos_profile", profile)
		invoice = self.make_pos_invoice(payments=[{"mode_of_payment": "Cash", "amount": 180}])
		invoice.submit()
		# The return is made with another profile.
		frappe.db.set_value("Books POS Opening Entry", shift, "pos_profile", make_profile())

		refund = map_return(invoice.doctype, invoice.name).insert()

		self.assertEqual((invoice.pos_profile, refund.pos_profile), (profile, profile))

	def test_pos_invoice_is_dated_at_checkout(self):
		yesterday = getdate(add_days(now_datetime(), -1))
		held = self.make_pos_invoice(posting_date=yesterday)
		invoice = make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			posting_date=yesterday,
			make_auto_payment=0,
		)

		held.submit()
		invoice.submit()

		self.assertEqual(getdate(held.reload().posting_date), getdate(now_datetime()))
		self.assertEqual(getdate(invoice.reload().posting_date), yesterday)

	def close_the_shift(self, counted_cash):
		"""Close the open shift and return the Cash method's own account, which cash takes without a shift."""
		close_shift(frappe.get_doc("Books POS Opening Entry", open_shift_name()), counted_cash)
		drawer = make_account("POS Drawer Cash", account_type="Cash").name
		set_mode_of_payment_account("Cash", drawer)
		frappe.db.set_single_value("Books Defaults", "sales_payment_account", None)
		return drawer

	def make_cashier(self):
		# A cashier cannot pick the Debit To account, so a POS sale takes this one, as set up.
		frappe.db.set_single_value("Books POS Settings", "default_account", self.receivable.name)
		cashier = ensure_user("pos-only-cashier@example.com", "Books Cashier")
		with self.set_user(cashier):
			# A cashier sells in their own shift.
			open_shift(0)
		return cashier

	def make_pos_invoice(self, **values):
		return make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			is_pos=1,
			**values,
		)


def counter_payments(invoice):
	return frappe.get_all(
		"Books Payment Entry Reference",
		filters={"reference_name": invoice.name, "docstatus": 1},
		pluck="parent",
	)


def account_balance(account):
	entries = frappe.get_all("Books GL Entry", filters={"account": account}, fields=["debit", "credit"])
	return sum(entry.debit - entry.credit for entry in entries)
