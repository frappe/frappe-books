import frappe
from frappe.api.v2 import run_doc_method
from frappe.client import get_list
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, getdate, now_datetime, set_request

from frappe_books.accounting.returns import map_return
from frappe_books.commerce.pos import open_shift_name, transacted_amounts
from frappe_books.frappe_books.doctype.books_pos_closing_shift.test_books_pos_closing_shift import (
	cash_amounts,
	close_shift,
)
from frappe_books.frappe_books.doctype.books_pos_opening_shift.test_books_pos_opening_shift import (
	make_profile,
	open_shift,
	start_pos_shift,
)
from frappe_books.frappe_books.doctype.books_sales_invoice.books_sales_invoice import (
	make_payment,
	pay_pos_invoice,
)
from frappe_books.patches import set_pos_invoice_profiles
from frappe_books.tests.accounting import (
	ensure_user,
	make_account,
	make_invoice,
	make_item,
	make_party,
	unique_name,
)


class IntegrationTestPosPayments(IntegrationTestCase):
	def setUp(self):
		start_pos_shift()
		self.counter = frappe.db.get_single_value("Books Pos Settings", "cash_account")
		self.receivable = make_account("POS Receivable", account_type="Receivable")
		self.income = make_account("POS Income", root_type="Income", account_type="Income Account")
		expense = make_account("POS Expense", root_type="Expense", account_type="Expense Account")
		frappe.db.set_single_value("Books Accounting Settings", "discount_account", expense.name)
		self.item = make_item(self.income.name, expense.name)
		self.party = make_party(self.receivable.name)

	def test_payment_for_a_pos_invoice_defaults_to_the_counter(self):
		invoice = self.make_pos_invoice()
		invoice.submit()

		payment = make_payment(invoice.name)

		self.assertEqual(payment.payment_account, self.counter)
		payment.insert().submit()
		self.assertEqual(invoice.reload().outstanding_amount, 0)

	def test_pos_cash_must_go_through_the_counter(self):
		invoice = self.make_pos_invoice()
		invoice.submit()
		payment = make_payment(invoice.name)
		payment.payment_account = make_account("Other Cash", account_type="Cash").name

		self.assertRaisesRegex(frappe.ValidationError, "counter cash account", payment.insert)

	def test_submit_pays_the_tendered_cash_and_keeps_the_change(self):
		invoice = self.make_pos_invoice(payments=[{"payment_method": "Cash", "amount": 200}])

		invoice.submit()

		payment = frappe.get_doc("Books Payment", counter_payments(invoice)[0])
		self.assertEqual((payment.amount, payment.payment_account), (180, self.counter))
		self.assertEqual((invoice.outstanding_amount, invoice.reload().status), (0, "Paid"))

	def test_a_cashier_lists_the_payments_a_paid_sale_made(self):
		invoice = self.make_pos_invoice(payments=[{"payment_method": "Cash", "amount": 200}])
		invoice.submit()

		# The query the POS runs after checkout to toast each payment.
		with self.set_user(ensure_user("pos-cashier@example.com", "Books User")):
			rows = get_list(
				"Books Payment For",
				parent="Books Payment",
				fields=["parent"],
				filters=[
					["reference_type", "=", "Books Sales Invoice"],
					["reference_name", "=", invoice.name],
				],
				order_by="creation asc",
				limit_page_length=0,
			)

		self.assertEqual(len(rows), 1)
		self.assertEqual([row.parent for row in rows], counter_payments(invoice))

	def test_a_submit_of_the_client_copy_pays_the_tendered_rows(self):
		invoice = self.make_pos_invoice(payments=[{"payment_method": "Cash", "amount": 200}])
		set_request(method="POST", path="/api/v2/method/run_doc_method")

		run_doc_method("submit", invoice.as_dict(convert_dates_to_str=True))

		invoice.reload()
		self.assertEqual((invoice.outstanding_amount, invoice.status), (0, "Paid"))

	def test_failed_payment_fails_the_submit(self):
		card = make_payment_method("Card", make_account("Card Clearing", account_type="Bank").name)
		# A card payment's account must be a bank or cash account, which this is not.
		card.db_set("account", self.income.name)
		invoice = self.make_pos_invoice(
			payments=[{"payment_method": card.name, "amount": 180, "reference_id": "R1"}]
		)

		# Raised inside the submit, so the request rolls the sale back with the payment.
		self.assertRaises(frappe.ValidationError, invoice.submit)

	def test_a_tendered_payment_needs_what_its_method_asks_for(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Please enter a reference number."):
			self.make_pos_invoice(payments=[{"payment_method": "Bank", "amount": 180}])

		card = make_payment_method("Card", make_account("Card Clearing", account_type="Bank").name)
		card.db_set("requires_clearance_date", 1)
		with self.assertRaisesRegex(frappe.ValidationError, "Please select a clearance date."):
			self.make_pos_invoice(
				payments=[{"payment_method": card.name, "amount": 180, "reference_id": "R1"}]
			)

	def test_tenders_are_rounded_to_the_currency_before_they_are_split(self):
		card = make_payment_method("Card", make_account("Card Clearing", account_type="Bank").name)
		invoice = self.make_pos_invoice(
			payments=[
				{"payment_method": card.name, "amount": 179.995, "reference_id": "R1"},
				{"payment_method": "Cash", "amount": 0.01},
			]
		)

		invoice.submit()

		amounts = [frappe.db.get_value("Books Payment", name, "amount") for name in counter_payments(invoice)]
		self.assertEqual(amounts, [180])
		self.assertEqual(invoice.reload().status, "Paid")

	def test_a_tendered_amount_must_be_above_zero(self):
		invoice = self.make_pos_invoice()
		invoice.append("payments", {"payment_method": "Cash", "amount": -5})

		self.assertRaisesRegex(
			frappe.ValidationError, "Please enter an amount greater than zero.", invoice.save
		)

	def test_non_cash_cannot_pay_more_than_is_due(self):
		invoice = self.make_pos_invoice()
		invoice.append("payments", {"payment_method": "Bank", "amount": 200, "reference_id": "R1"})

		self.assertRaisesRegex(frappe.ValidationError, "cannot exceed the outstanding", invoice.save)

	def test_only_pos_invoices_take_counter_payments(self):
		with self.assertRaisesRegex(frappe.ValidationError, "Only POS invoices"):
			make_invoice(
				"Books Sales Invoice",
				self.party.name,
				self.receivable.name,
				self.item.name,
				self.income.name,
				payments=[{"payment_method": "Cash", "amount": 180}],
			)

	def test_submitted_pos_invoice_is_paid_at_the_counter(self):
		card = make_payment_method("Card", make_account("Card Clearing", account_type="Bank").name)
		invoice = self.make_pos_invoice()
		invoice.submit()

		names = pay_pos_invoice(
			invoice.name, [{"payment_method": card.name, "amount": 180, "reference_id": "R1"}]
		)

		payment = frappe.get_doc("Books Payment", names[0])
		self.assertEqual((payment.payment_account, payment.reference_id), (card.account, "R1"))
		self.assertEqual(invoice.reload().outstanding_amount, 0)

	def test_refund_is_paid_from_the_counter(self):
		invoice = self.make_pos_invoice(payments=[{"payment_method": "Cash", "amount": 180}])
		invoice.submit()
		refund = map_return(invoice.doctype, invoice.name)
		refund.append("payments", {"payment_method": "Cash", "amount": 180})

		refund.insert().submit()

		payment = frappe.get_doc("Books Payment", counter_payments(refund)[0])
		self.assertEqual((payment.payment_type, payment.payment_account), ("Pay", self.counter))
		self.assertEqual(transacted_amounts(invoice.date, now_datetime(), frappe.session.user), {"Cash": 0})

	def test_a_refund_cannot_pay_back_more_than_is_due(self):
		invoice = self.make_pos_invoice(payments=[{"payment_method": "Cash", "amount": 180}])
		invoice.submit()
		refund = map_return(invoice.doctype, invoice.name)
		refund.append("payments", {"payment_method": "Cash", "amount": 200})

		self.assertRaisesRegex(frappe.ValidationError, "Refund amount cannot exceed", refund.insert)
		refund.payments = []
		refund.insert().submit()
		with self.assertRaisesRegex(frappe.ValidationError, "Refund amount cannot exceed"):
			pay_pos_invoice(refund.name, [{"payment_method": "Cash", "amount": 200}])

	def test_a_return_submitted_without_refund_is_refunded_later(self):
		invoice = self.make_pos_invoice(payments=[{"payment_method": "Cash", "amount": 180}])
		invoice.submit()
		refund = map_return(invoice.doctype, invoice.name).insert()
		refund.submit()
		self.assertEqual(refund.outstanding_amount, -180)

		names = pay_pos_invoice(refund.name, [{"payment_method": "Cash", "amount": 180}])

		payment = frappe.get_doc("Books Payment", names[0])
		self.assertEqual((payment.payment_type, payment.payment_account), ("Pay", self.counter))
		self.assertEqual(refund.reload().outstanding_amount, 0)

	def test_pos_cash_without_a_shift_goes_to_the_methods_account(self):
		invoice = self.make_pos_invoice()
		invoice.submit()
		drawer = self.close_the_shift(0)

		payment = make_payment(invoice.name)

		self.assertEqual(payment.payment_account, drawer)
		payment.payment_account = self.counter
		self.assertRaisesRegex(frappe.ValidationError, "Only cash for POS invoices", payment.insert)

	def test_a_refund_without_a_shift_comes_from_the_methods_account(self):
		invoice = self.make_pos_invoice(payments=[{"payment_method": "Cash", "amount": 180}])
		invoice.submit()
		drawer = self.close_the_shift(180)
		refund = map_return(invoice.doctype, invoice.name)
		refund.append("payments", {"payment_method": "Cash", "amount": 180})

		refund.insert().submit()

		payment = frappe.get_doc("Books Payment", counter_payments(refund)[0])
		self.assertEqual((payment.payment_type, payment.payment_account), ("Pay", drawer))

	def test_paying_a_sale_at_the_counter_needs_an_open_shift(self):
		invoice = self.make_pos_invoice()
		invoice.submit()
		self.close_the_shift(0)

		with self.assertRaisesRegex(frappe.ValidationError, "Open a POS shift"):
			pay_pos_invoice(invoice.name, [{"payment_method": "Cash", "amount": 180}])

	def test_pos_cash_takes_the_counter_only_in_the_payers_own_shift(self):
		invoice = self.make_pos_invoice()
		invoice.submit()
		drawer = make_account("POS Drawer Cash", account_type="Cash").name
		frappe.db.set_value("Books Payment Method", "Cash", "account", drawer)

		# Another user's open shift does not count.
		with self.set_user(ensure_user("pos-shiftless@example.com", "Books User")):
			self.assertEqual(make_payment(invoice.name).payment_account, drawer)
			with self.assertRaisesRegex(frappe.ValidationError, "Open a POS shift"):
				pay_pos_invoice(invoice.name, [{"payment_method": "Cash", "amount": 180}])

	def test_a_cashier_sells_and_refunds_at_the_counter_but_cannot_cancel_or_pay(self):
		with self.set_user(self.make_cashier()):
			invoice = self.make_pos_invoice(payments=[{"payment_method": "Cash", "amount": 180}])
			invoice.submit()
			self.assertRaises(frappe.PermissionError, invoice.cancel)
			self.assertRaises(frappe.PermissionError, make_payment, invoice.name)
			refund = map_return(invoice.doctype, invoice.name)
			refund.append("payments", {"payment_method": "Cash", "amount": 180})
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
		invoice = self.make_pos_invoice(payments=[{"payment_method": "Cash", "amount": 180}])
		invoice.submit()
		with self.set_user(cashier):
			own = self.make_pos_invoice(payments=[{"payment_method": "Cash", "amount": 180}])
			own.submit()

		readable = frappe.get_list("Books Payment", user=cashier, pluck="name")
		self.assertIn(counter_payments(own)[0], readable)
		self.assertNotIn(counter_payments(invoice)[0], readable)

	def test_closing_shift_reconciles_counter_payments(self):
		shift = frappe.get_doc("Books Pos Opening Shift", open_shift_name())
		self.make_pos_invoice(payments=[{"payment_method": "Cash", "amount": 200}]).submit()

		closing = close_shift(shift, 180)

		self.assertEqual(cash_amounts(closing).difference_amount, 0)
		self.assertEqual(account_balance(self.counter), 0)

	def test_a_pos_sale_keeps_the_profile_it_was_sold_with(self):
		profile = make_profile(can_change_rate=1, can_edit_discount=1)
		shift = open_shift_name()
		frappe.db.set_value("Books Pos Opening Shift", shift, "pos_profile", profile)
		invoice = self.make_pos_invoice(payments=[{"payment_method": "Cash", "amount": 180}])
		invoice.submit()
		# The return is made with another profile, and its own copy is dropped.
		frappe.db.set_value("Books Pos Opening Shift", shift, "pos_profile", make_profile())
		refund = map_return(invoice.doctype, invoice.name)
		refund.pos_profile = None

		refund.insert()

		self.assertEqual((invoice.pos_profile, refund.pos_profile), (profile, profile))

	def test_the_patch_records_the_profile_of_existing_pos_sales(self):
		invoice = self.make_pos_invoice()
		invoice.submit()
		invoice.db_set("pos_profile", None)
		profile = make_profile()
		frappe.db.set_single_value("Books Pos Settings", "pos_profile", profile)

		set_pos_invoice_profiles.execute()

		self.assertEqual(invoice.reload().pos_profile, profile)

	def test_pos_invoice_is_dated_at_checkout(self):
		yesterday = add_days(now_datetime(), -1)
		held = self.make_pos_invoice(date=yesterday)
		invoice = make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			date=yesterday,
			make_auto_payment=0,
		)

		held.submit()
		invoice.submit()

		self.assertEqual(getdate(held.reload().date), getdate(now_datetime()))
		self.assertEqual(getdate(invoice.reload().date), getdate(yesterday))

	def close_the_shift(self, counted_cash):
		"""Close the open shift and return the Cash method's own account, which cash takes without a shift."""
		close_shift(frappe.get_doc("Books Pos Opening Shift", open_shift_name()), counted_cash)
		drawer = make_account("POS Drawer Cash", account_type="Cash").name
		frappe.db.set_value("Books Payment Method", "Cash", "account", drawer)
		frappe.db.set_single_value("Books Defaults", "sales_payment_account", None)
		return drawer

	def make_cashier(self):
		# A cashier cannot pick the account, so a POS sale takes this one, as set up.
		frappe.db.set_single_value("Books Pos Settings", "default_account", self.receivable.name)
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
		"Books Payment For",
		filters={"reference_name": invoice.name, "docstatus": 1},
		pluck="parent",
	)


def make_payment_method(label, account):
	return frappe.get_doc(
		{"doctype": "Books Payment Method", "name": unique_name(label), "type": "Bank", "account": account}
	).insert()


def account_balance(account):
	entries = frappe.get_all("Books Ledger Entry", filters={"account": account}, fields=["debit", "credit"])
	return sum(entry.debit - entry.credit for entry in entries)
