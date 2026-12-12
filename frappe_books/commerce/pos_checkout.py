"""POS checkout: paying for a POS sale with its tenders."""

import frappe
from frappe import _

from frappe_books.accounting import settlement
from frappe_books.accounting.money import rounded, sum_decimal
from frappe_books.accounting.payment import submit_invoice_payment, validate_payment_details
from frappe_books.commerce.pos import is_cash_method, open_shift_name


def validate_tenders(invoice):
	"""Only POS sales take tenders. Each needs what its method asks for, and they pay at most what is due."""
	if invoice.payments and not invoice.is_pos:
		frappe.throw(_("Only POS invoices take counter payments."))
	for row in invoice.payments:
		validate_payment_details(row.mode_of_payment, row.reference_no, row.clearance_date)
	counter_payment_amounts(invoice.payments, settlement.due(invoice), bool(invoice.return_against))


def require_open_shift(invoice):
	"""A POS checkout needs the cashier's open shift; a refund does not."""
	if not invoice.return_against and not open_shift_name():
		frappe.throw(_("Open a POS shift before checking out a POS invoice."))


def pay_tenders(invoice, rows):
	"""Submit a payment for each tendered row and return their names.

	The tenders together may pay less than is due only with partial payments on. The payments skip
	permission checks, so the caller must have the right to submit the invoice.
	"""
	tenders = counter_payment_amounts(rows, settlement.due(invoice), bool(invoice.return_against))
	if tenders:
		validate_partial_payment(invoice, sum_decimal(tender.amount for tender in tenders))
	return [submit_invoice_payment(invoice, tender) for tender in tenders]


def counter_payment_amounts(rows, due, is_return=False):
	"""Return the tenders as they pay, rounded to the currency, non-cash rows first. Cash beyond what a sale
	owes is change."""
	tenders = []
	for row in sorted(rows, key=lambda row: is_cash_method(row.mode_of_payment)):
		tendered = rounded(row.amount)
		if tendered <= 0:
			frappe.throw(_("Please enter an amount greater than zero."))
		if tendered > due and is_return:
			frappe.throw(_("Refund amount cannot exceed the outstanding amount."))
		if tendered > due and not is_cash_method(row.mode_of_payment):
			frappe.throw(_("Non-cash payment amount cannot exceed the outstanding amount."))
		paid = min(tendered, due)
		due -= paid
		if paid:
			tenders.append(_tender(row, paid))
	return tenders


def validate_partial_payment(invoice, amount):
	"""A sale's tenders together may pay less than it owes only with partial payments on."""
	if amount < settlement.due(invoice) and not frappe.db.get_single_value(
		"Books Accounting Settings", "enable_partial_payment"
	):
		frappe.throw(
			_("Enable partial payments to pay less than the outstanding amount of {0}.").format(invoice.name)
		)


def _tender(row, amount):
	return frappe._dict(
		mode_of_payment=row.mode_of_payment,
		amount=amount,
		reference_no=row.reference_no,
		clearance_date=row.clearance_date,
	)
