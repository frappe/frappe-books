# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.utils import nowdate, nowtime

from frappe_books.accounting import settlement
from frappe_books.accounting.invoice import PostingInvoiceController
from frappe_books.accounting.money import as_decimal, rounded, sum_decimal
from frappe_books.accounting.payment import (
	map_invoice_payment,
	mode_payment_account,
	payment_account_field,
	validate_payment_details,
)
from frappe_books.accounting.returns import map_return
from frappe_books.commerce import loyalty, pricing
from frappe_books.commerce.pos import (
	counter_payment_amounts,
	open_shift_name,
	pos_profile,
	validate_partial_payment,
)
from frappe_books.inventory.availability import validate_pos_stock
from frappe_books.inventory.invoice_transfer import default_location, map_invoice_transfer
from frappe_books.inventory.stock import fill_serial_numbers, parse_serial_numbers
from frappe_books.permissions import sells_only_at_pos
from frappe_books.preview import Edits

# The row fields whose edit changes how many serial numbers a row needs.
QUANTITY_FIELDS = {"qty", "stock_qty", "uom"}


class BooksSalesInvoice(PostingInvoiceController):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from frappe_books.frappe_books.doctype.books_item_wise_tax_detail.books_item_wise_tax_detail import (
			BooksItemWiseTaxDetail,
		)
		from frappe_books.frappe_books.doctype.books_pricing_rule_detail.books_pricing_rule_detail import (
			BooksPricingRuleDetail,
		)
		from frappe_books.frappe_books.doctype.books_sales_invoice_item.books_sales_invoice_item import (
			BooksSalesInvoiceItem,
		)
		from frappe_books.frappe_books.doctype.books_sales_invoice_payment.books_sales_invoice_payment import (
			BooksSalesInvoicePayment,
		)
		from frappe_books.frappe_books.doctype.books_sales_taxes_and_charges.books_sales_taxes_and_charges import (
			BooksSalesTaxesandCharges,
		)

		amended_from: DF.Link | None
		base_grand_total: DF.Currency
		company: DF.Link | None
		conversion_rate: DF.Float
		coupon_code: DF.Link | None
		currency: DF.Link | None
		customer: DF.Link
		debit_to: DF.Link
		discount_after_tax: DF.Check
		discount_after_tax_amount: DF.Currency
		grand_total: DF.Currency
		gross_total: DF.Currency
		is_fully_returned: DF.Check
		is_pos: DF.Check
		is_return: DF.Check
		item_wise_tax_details: DF.Table[BooksItemWiseTaxDetail]
		items: DF.Table[BooksSalesInvoiceItem]
		loyalty_amount: DF.Currency
		loyalty_points: DF.Int
		loyalty_program: DF.Link | None
		make_auto_payment: DF.Check
		make_auto_stock_transfer: DF.Check
		naming_series: DF.Link
		net_total: DF.Currency
		outstanding_amount: DF.Currency
		payable_amount: DF.Currency
		payments: DF.Table[BooksSalesInvoicePayment]
		posting_date: DF.Date
		pos_profile: DF.Link | None
		posting_time: DF.Time | None
		pricing_rules: DF.Table[BooksPricingRuleDetail]
		redeem_loyalty_points: DF.Check
		return_against: DF.Link | None
		selling_price_list: DF.Link | None
		status: DF.Literal[
			"Draft", "Unpaid", "Partly Paid", "Paid", "Return", "Credit Note Issued", "Cancelled"
		]
		stock_not_transferred: DF.Float
		taxes: DF.Table[BooksSalesTaxesandCharges]
		taxes_and_charges: DF.Link | None
		terms: DF.TextEditor | None
		total_discount: DF.Currency
		total_taxes_and_charges: DF.Currency
	# end: auto-generated types

	transaction_type = "sales"
	is_purchase = False
	party_type = "Books Customer"
	party_field = "customer"
	party_account_type = "Receivable"
	party_account_field = "debit_to"
	party_default_fields = (*PostingInvoiceController.party_default_fields, "loyalty_program")
	item_account_field = "income_account"

	def populate_party_defaults(self):
		"""Also join the customer's loyalty program; a return keeps its original's."""
		party = super().populate_party_defaults()
		if party and not self.return_against:
			self.loyalty_program = party.loyalty_program
		return party

	def set_loyalty_amount(self):
		"""What redeemed points pay, in the company currency; a return gives back its share of its original's."""
		if self.return_against:
			loyalty.set_return_redemption(self)
		self.loyalty_amount = loyalty.redemption_amount(self)

	@property
	def redeemed_amount(self):
		"""What redeemed points pay, in the invoice currency."""
		return as_decimal(self.loyalty_amount) / as_decimal(self.conversion_rate or 1)

	@property
	def payable_amount(self):
		"""What the customer pays: the grand total less what redeemed points pay."""
		return rounded(as_decimal(self.grand_total) - self.redeemed_amount, self.currency)

	def get_ledger_posting(self):
		"""Also expense the redeemed loyalty points, which pay part of what the party owes."""
		posting = super().get_ledger_posting()
		redeemed = self.redeemed_amount
		if redeemed:
			posting.on_party_side(loyalty.loyalty_expense_account(self), redeemed)
			posting.on_item_side(self.debit_to, redeemed, self.party)
		return posting

	@frappe.whitelist()
	def preview(self, check_coupons: bool = False, changed: list[str] | None = None):
		"""Also give a POS sale's serialised rows serial numbers in stock where it ships from.

		A row whose quantity or unit changed picks them again when its own no longer match.
		"""
		super().preview(check_coupons, changed)
		if self.is_pos and not self.return_against:
			edits = Edits(changed)
			for row in self.items:
				if edits.of(row) & QUANTITY_FIELDS and _serial_count(row) != abs(as_decimal(row.stock_qty)):
					row.serial_no = None
			fill_serial_numbers(self.items, default_location(self))

	def before_validate(self):
		if self.return_against:
			# A return is a POS sale exactly when its original is.
			self.is_pos = frappe.db.get_value(self.doctype, self.return_against, "is_pos")
		if self.is_pos and self._action == "submit":
			# A POS sale is dated when it is checked out.
			self.posting_date, self.posting_time = nowdate(), nowtime()
		super().before_validate()

	def validate(self):
		if not self.is_pos and sells_only_at_pos():
			frappe.throw(_("Books Cashiers sell only through the Point of Sale."), frappe.PermissionError)
		super().validate()
		loyalty.validate_invoice_loyalty(self)
		if self.is_pos:
			# Ship in the submit transaction, so a stock error also rejects the sale.
			self.make_auto_stock_transfer = 1
			self.set_pos_profile()
		if self.is_held_to_pos_limits():
			self.validate_pos_permissions()
		self.validate_payments()

	def set_pos_profile(self):
		"""Record the profile a POS sale is held to, so it prints the same for everyone; a return keeps its original's."""
		if not self.return_against:
			self.pos_profile = pos_profile()

	def is_held_to_pos_limits(self):
		"""POS sales keep the POS rates and discounts; with POS on, so do all sales of users who cannot change them."""
		if self.return_against:
			return False
		if self.is_pos:
			return True
		pos_enabled = frappe.db.get_single_value("Books Inventory Settings", "enable_point_of_sale")
		return bool(pos_enabled) and not frappe.has_permission("Books POS Settings", "write")

	def validate_payments(self):
		if self.payments and not self.is_pos:
			frappe.throw(_("Only POS invoices take counter payments."))
		for row in self.payments:
			validate_payment_details(row.mode_of_payment, row.reference_no, row.clearance_date)
		counter_payment_amounts(self.payments, settlement.due(self), bool(self.return_against))

	def before_submit(self):
		super().before_submit()
		if self.is_pos and not self.return_against:
			if not open_shift_name():
				frappe.throw(_("Open a POS shift before submitting a POS invoice."))
			validate_pos_stock(self.items)

	def on_submit(self):
		super().on_submit()
		self.update_coupon_usage(1)
		loyalty.process_invoice(self)
		self.pay_at_counter(self.payments)

	def on_cancel(self):
		super().on_cancel()
		self.update_coupon_usage(-1)
		loyalty.reverse_invoice(self)

	def update_coupon_usage(self, delta):
		"""Count the coupons as used, or unused on cancel; a return uses none."""
		if not self.return_against:
			pricing.update_coupon_usage(self, delta)

	def pay_at_counter(self, rows):
		"""Submit a payment for each tendered row and return their names.

		The tenders together may pay less than is due only with partial payments on.
		"""
		amounts = counter_payment_amounts(rows, settlement.due(self), bool(self.return_against))
		if amounts:
			validate_partial_payment(self, sum_decimal(amount for _row, amount in amounts))
		names = [self.make_counter_payment(row, amount) for row, amount in amounts]
		settlement.reload_balance(self)
		return names

	def make_counter_payment(self, row, amount):
		# The sale takes its money, so it needs no right to make payments.
		payment = map_invoice_payment(self.doctype, self.name, ignore_permissions=True)
		payment.flags.ignore_permissions = True
		payment.update(
			{
				"mode_of_payment": row.mode_of_payment,
				payment_account_field(payment.payment_type): mode_payment_account(row.mode_of_payment, self),
				"paid_amount": amount,
				"reference_no": row.reference_no,
				"clearance_date": row.clearance_date,
			}
		)
		payment.references[0].allocated_amount = amount
		payment.insert()
		payment.submit()
		return payment.name

	def validate_pos_permissions(self):
		"""Hold the rows to the rates and discounts the POS profile allows."""
		rows = [row for row in self.items if not row.is_free_item]
		if not pricing.pos_setting("allow_rate_change"):
			self._validate_pos_rates(rows)
		if not pricing.pos_setting("allow_discount_change"):
			self._validate_pos_discounts(rows)

	def _validate_pos_rates(self, rows):
		rates = pricing.standard_rates(self)
		for row in rows:
			rate = pricing.standard_rate(row, rates)
			# Rows without a standard rate, or priced by a rule, keep the rate they have.
			if rate is None or pricing.is_rule_priced(row, "rate"):
				continue
			if rounded(row.price_list_rate, self.currency) != rounded(rate, self.currency):
				frappe.throw(
					_("The POS profile does not allow changing the rate of {0}.").format(row.item_code)
				)

	def _validate_pos_discounts(self, rows):
		for row in rows:
			if pricing.is_rule_priced(row, "discount"):
				continue
			if as_decimal(row.discount_percentage) or as_decimal(row.discount_amount):
				frappe.throw(
					_("The POS profile does not allow editing the discount of {0}.").format(row.item_code)
				)


@frappe.whitelist(methods=["POST"])
def pay_pos_invoice(invoice: str, payments: list[dict]) -> list[str]:
	"""Pay a submitted POS invoice at the counter and return the payment names."""
	doc = frappe.get_doc("Books Sales Invoice", invoice, for_update=True)
	doc.check_permission("submit")
	if not (doc.is_pos and doc.docstatus == 1):
		frappe.throw(_("Only submitted POS invoices can be paid at the counter."))
	if not doc.return_against and not open_shift_name():
		frappe.throw(_("Open a POS shift before taking payment for a POS invoice."))
	return doc.pay_at_counter([frappe._dict(row) for row in payments])


@frappe.whitelist()
def make_payment(source_name: str):
	return map_invoice_payment("Books Sales Invoice", source_name)


@frappe.whitelist()
def make_return(source_name: str):
	return map_return("Books Sales Invoice", source_name)


@frappe.whitelist()
def make_delivery_note(source_name: str):
	return map_invoice_transfer("Books Sales Invoice", source_name)


def _serial_count(row):
	return len(parse_serial_numbers(row.serial_no))
