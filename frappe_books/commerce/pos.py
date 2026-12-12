"""Point-of-sale shift state, reconciliation amounts, and cash journals."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.query_builder import Order
from frappe.utils import get_datetime, getdate

from frappe_books.accounting.money import as_decimal, currency_unit, rounded


def open_shift_name(user=None):
	"""Return the user's submitted opening shift that has no submitted closing shift."""
	return _open_shift(user or frappe.session.user)


def any_open_shift():
	"""Return an open shift of any user."""
	return _open_shift()


def _open_shift(user=None):
	opening = frappe.qb.DocType("Books POS Opening Entry")
	closing = frappe.qb.DocType("Books POS Closing Entry")
	query = (
		frappe.qb.from_(opening)
		.left_join(closing)
		.on((closing.pos_opening_entry == opening.name) & (closing.docstatus == 1))
		.select(opening.name)
		.where((opening.docstatus == 1) & closing.name.isnull())
		.orderby(opening.period_start_date, order=Order.desc)
		.limit(1)
	)
	if user:
		query = query.where(opening.owner == user)
	names = query.run(pluck=True)
	return names[0] if names else None


def latest_shift(user, after=None):
	"""The user's latest submitted shift, opened after `after` if given. Only a cashier's latest shift can be open.

	A locking read sees the shifts opened after this request's first read."""
	filters = {"owner": user, "docstatus": 1}
	if after:
		filters["period_start_date"] = [">", after]
	return frappe.db.get_value(
		"Books POS Opening Entry", filters, "name", order_by="period_start_date desc", for_update=True
	)


def is_open_shift(shift):
	"""Whether the shift has no submitted closing, by a locking read."""
	filters = {"pos_opening_entry": shift, "docstatus": 1}
	return not frappe.db.get_value("Books POS Closing Entry", filters, "name", for_update=True)


def pos_profile():
	"""Return the POS profile of the user's open shift, else that of POS Settings."""
	shift = open_shift_name()
	profile = shift and frappe.db.get_value("Books POS Opening Entry", shift, "pos_profile")
	return profile or frappe.db.get_single_value("Books POS Settings", "pos_profile")


def pos_customer():
	"""Return the customer of the POS profile in use, else the Books Defaults POS customer."""
	profile = pos_profile()
	customer = profile and frappe.db.get_value("Books POS Profile", profile, "customer")
	return customer or frappe.db.get_single_value("Books Defaults", "pos_customer")


def counter_cash_account():
	"""Return the account that POS cash goes through until the shift closes."""
	account = frappe.db.get_single_value("Books POS Settings", "cash_account")
	if not account:
		frappe.throw(_("POS Counter Cash Account is not set. Please set it on POS Settings"))
	return account


def is_cash_method(payment_method):
	"""Cash-type methods go through the counter, which the POS shift counts and reconciles."""
	return frappe.get_cached_value("Books Mode of Payment", payment_method, "type") == "Cash"


def takes_counter_cash(invoices, payment_method, user=None):
	"""Cash for POS invoices goes through the counter while the payer has an open shift, which closing it reconciles."""
	return (
		any(invoice.get("is_pos") for invoice in invoices)
		and bool(payment_method)
		and is_cash_method(payment_method)
		and bool(open_shift_name(user))
	)


def lock_pos_settings():
	"""Lock POS Settings so shift state changes run one at a time."""
	settings = frappe.get_doc("Books POS Settings", for_update=True)
	if not settings.cash_account:
		frappe.throw(_("POS Counter Cash Account is not set. Please set it on POS Settings"))
	return settings


def transacted_amounts(from_date, to_date, user):
	"""Sum the user's submitted POS payments made from `from_date` to `to_date`, by payment method; refunds count against."""
	return _amounts_by_method(_shift_payments(from_date, to_date, user))


def count_payments(closing, from_date, to_date, user):
	"""Mark the user's submitted POS payments made from `from_date` to `to_date` as counted by `closing`, and
	sum them by payment method. An update reads the latest payments, which a plain read may not."""
	payment = frappe.qb.DocType("Books Payment Entry")
	(
		frappe.qb.update(payment)
		.set(payment.pos_closing_entry, closing)
		.where(_shift_payments(from_date, to_date, user) & payment.pos_closing_entry.isnull())
		.run()
	)
	return _amounts_by_method(payment.pos_closing_entry == closing)


def uncount_payments(closing):
	"""The payments `closing` counted are no longer counted, once it is cancelled."""
	payment = frappe.qb.DocType("Books Payment Entry")
	frappe.qb.update(payment).set(payment.pos_closing_entry, None).where(
		payment.pos_closing_entry == closing
	).run()


def _shift_payments(from_date, to_date, user):
	payment = frappe.qb.DocType("Books Payment Entry")
	return (
		(payment.docstatus == 1)
		& (payment.owner == user)
		& payment.creation[get_datetime(from_date) : get_datetime(to_date)]
		& payment.name.isin(pos_payment_names())
	)


def _amounts_by_method(condition):
	payment = frappe.qb.DocType("Books Payment Entry")
	payments = (
		frappe.qb.from_(payment)
		.select(payment.mode_of_payment, payment.payment_type, payment.paid_amount)
		.where(condition)
		.run(as_dict=True)
	)
	result = defaultdict(as_decimal)
	for row in payments:
		sign = -1 if row.payment_type == "Pay" else 1
		result[row.mode_of_payment] += sign * as_decimal(row.paid_amount)
	return {method: rounded(amount) for method, amount in result.items()}


def validate_cash_rows(rows):
	for row in rows:
		if as_decimal(row.denomination) < currency_unit() or int(row.get("count") or 0) < 0:
			frappe.throw(
				_(
					"Cash denominations must be at least the smallest currency unit and counts cannot be negative."
				)
			)


def validate_payment_not_closed(payment):
	"""A closed shift has counted its POS payments, so they cannot be cancelled until its closing is. The POS
	Settings lock waits for a closing that is counting the payment."""
	if not _pays_pos_invoices(payment):
		return
	frappe.get_doc("Books POS Settings", for_update=True)
	closing = frappe.db.get_value(payment.doctype, payment.name, "pos_closing_entry", for_update=True)
	if closing:
		frappe.throw(
			_("POS shift closing {0} has counted payment {1}. Cancel the closing first.").format(
				closing, payment.name
			)
		)


def _pays_pos_invoices(payment):
	invoices = [
		row.reference_name for row in payment.references if row.reference_doctype == "Books Sales Invoice"
	]
	return bool(invoices) and frappe.db.exists("Books Sales Invoice", {"name": ["in", invoices], "is_pos": 1})


def cash_total(rows):
	return rounded(sum((as_decimal(row.denomination) * int(row.count or 0) for row in rows), as_decimal(0)))


def cash_account():
	if not frappe.db.exists("Books Account", "Cash"):
		frappe.throw(_("The standard Cash account is required for POS shifts."))
	return "Cash"


def make_cash_journal(posting_date, rows, remark):
	"""Submit a cash journal of the rows' non-zero net per account, as the counter can be the cash account."""
	net = defaultdict(as_decimal)
	for account, debit, credit in rows:
		net[account] += as_decimal(debit) - as_decimal(credit)
	accounts = [
		{
			"account": account,
			"debit_in_account_currency": rounded(max(amount, 0)),
			"credit_in_account_currency": rounded(max(-amount, 0)),
		}
		for account, amount in net.items()
		if rounded(amount)
	]
	if not accounts:
		return None
	journal = frappe.get_doc(
		{
			"doctype": "Books Journal Entry",
			"voucher_type": "Cash Entry",
			"posting_date": getdate(posting_date),
			"user_remark": remark,
			"accounts": accounts,
		}
	).insert(ignore_permissions=True)
	journal.submit()
	return journal.name


def cancel_cash_journal(name):
	if not name:
		return
	journal = frappe.get_doc("Books Journal Entry", name)
	journal.flags.ignore_permissions = True
	journal.cancel()


def pos_payment_names():
	"""A subquery of the payments that settle POS invoices."""
	reference = frappe.qb.DocType("Books Payment Entry Reference")
	invoice = frappe.qb.DocType("Books Sales Invoice")
	return (
		frappe.qb.from_(reference)
		.join(invoice)
		.on(reference.reference_name == invoice.name)
		.select(reference.parent)
		.where(
			(reference.parenttype == "Books Payment Entry")
			& (reference.reference_doctype == "Books Sales Invoice")
			& (invoice.is_pos == 1)
		)
	)
