"""Loyalty-program validation, accrual, redemption, and expiry."""

from collections import defaultdict
from datetime import date
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _
from frappe.query_builder.functions import Coalesce, Sum
from frappe.utils import add_days, getdate, now_datetime, nowdate

from frappe_books.accounting.money import as_decimal, rounded, sum_decimal

ENTRY = "Books Loyalty Point Entry"


@frappe.whitelist()
def get_loyalty_program_details_with_points(customer: str, loyalty_program: str | None = None) -> dict:
	"""The customer's loyalty program, or `loyalty_program`, with the points they can redeem now."""
	frappe.has_permission("Books Customer", "read", doc=customer, throw=True)
	program = loyalty_program or frappe.db.get_value("Books Customer", customer, "loyalty_program")
	if not program:
		return {}
	conversion_factor = frappe.db.get_value("Books Loyalty Program", program, "conversion_factor")
	return {
		"loyalty_program": program,
		"loyalty_points": get_available_points(customer, program),
		"conversion_factor": conversion_factor,
	}


def validate_invoice_loyalty(invoice):
	if not invoice.get("loyalty_program"):
		return
	if invoice.redeem_loyalty_points and not invoice.return_against:
		_validate_redemption(invoice)


def _validate_redemption(invoice):
	points = int(invoice.loyalty_points or 0)
	if points < 0:
		frappe.throw(_("Loyalty points cannot be negative."))
	if not points:
		frappe.throw(_("Enter the loyalty points to redeem."))
	program = frappe.get_doc("Books Loyalty Program", invoice.loyalty_program)
	_validate_redeemable(program, invoice.posting_date)
	_lock_customer(invoice.customer)
	available = get_available_points(invoice.customer, program.name, for_update=True)
	if points > available:
		frappe.throw(
			_("Customer {0} has only {1} available loyalty points.").format(invoice.customer, available)
		)
	if redemption_amount(invoice) > as_decimal(invoice.base_grand_total):
		frappe.throw(_("Loyalty redemption cannot exceed the invoice total."))


def set_return_redemption(invoice):
	"""Give a return its share of the points its original invoice redeemed, by its grand total, as
	negative points."""
	original = frappe.db.get_value(
		invoice.doctype,
		invoice.return_against,
		["redeem_loyalty_points", "loyalty_points", "loyalty_program", "base_grand_total"],
		as_dict=True,
	)
	if not original:
		return
	invoice.redeem_loyalty_points = original.redeem_loyalty_points
	invoice.loyalty_points = 0
	if not (original.redeem_loyalty_points and as_decimal(original.base_grand_total)):
		return
	share = _base_total(invoice) / _base_total(original)
	unrestored = original.loyalty_points - _restored_points(invoice)
	invoice.loyalty_points = -min(int(_whole(original.loyalty_points * share)), unrestored)


def redemption_amount(invoice):
	"""What the redeemed points pay, in the company currency."""
	if not invoice.get("redeem_loyalty_points") or not invoice.get("loyalty_program"):
		return as_decimal(0)
	conversion = frappe.db.get_value("Books Loyalty Program", invoice.loyalty_program, "conversion_factor")
	return rounded(as_decimal(invoice.loyalty_points) * as_decimal(conversion))


def loyalty_expense_account(invoice):
	if not invoice.get("loyalty_program"):
		return None
	return frappe.db.get_value("Books Loyalty Program", invoice.loyalty_program, "expense_account")


def process_invoice(invoice):
	if not invoice.get("loyalty_program"):
		return
	_lock_customer(invoice.customer)
	program = frappe.get_doc("Books Loyalty Program", invoice.loyalty_program)
	if invoice.return_against:
		_reverse_original_points(invoice)
	elif invoice.redeem_loyalty_points:
		_redeem_points(invoice, program)
	elif _is_active(program, invoice.posting_date):
		_earn_points(invoice, program)
	update_customer_points(invoice.customer)


def reverse_invoice(invoice):
	if not invoice.get("loyalty_program"):
		return
	_lock_customer(invoice.customer)
	frappe.db.delete(ENTRY, {"invoice": invoice.name})
	_validate_balance(invoice.customer, invoice.loyalty_program)
	if invoice.redeem_loyalty_points and not invoice.return_against:
		_update_program_usage(invoice.loyalty_program, -1)
	update_customer_points(invoice.customer)


def get_available_points(customer, loyalty_program=None, on_date=None, for_update=False):
	"""The customer's live points. `for_update` reads the latest ones, for a caller holding the customer's lock."""
	entry = frappe.qb.DocType(ENTRY)
	query = (
		frappe.qb.from_(entry)
		.select(entry.loyalty_points)
		.where(entry.customer == customer)
		.where(_is_live(entry, on_date))
	)
	if loyalty_program:
		query = query.where(entry.loyalty_program == loyalty_program)
	if for_update:
		query = query.for_update()
	return sum(int(points) for (points,) in query.run())


def update_customer_points(customer):
	points = get_available_points(customer, for_update=True)
	frappe.db.set_value("Books Customer", customer, "loyalty_points", points)


def program_uses(program):
	"""How many submitted sales redeem points of the program; returns give none back, cancelling does."""
	filters = {"loyalty_program": program, "redeem_loyalty_points": 1, "docstatus": 1}
	return frappe.db.count("Books Sales Invoice", {**filters, "return_against": ["is", "not set"]})


def program_status(program):
	"""Expired after its last day, Maxed at its use limit, else Active while enabled."""
	if getdate(program.to_date) < getdate(nowdate()):
		return "Expired"
	if program.maximum_use and program.used >= program.maximum_use:
		return "Maxed"
	return "Active" if program.is_enabled else "Disabled"


def expire_programs_and_points():
	frappe.db.set_value(
		"Books Loyalty Program",
		{"status": ["!=", "Expired"], "to_date": ["<", getdate(nowdate())]},
		{"is_enabled": 0, "status": "Expired"},
	)
	customer = frappe.qb.DocType("Books Customer")
	entry = frappe.qb.DocType(ENTRY)
	points = Coalesce(
		frappe.qb.from_(entry)
		.select(Sum(entry.loyalty_points))
		.where(entry.customer == customer.name)
		.where(_is_live(entry)),
		0,
	)
	(
		frappe.qb.update(customer)
		.set(customer.loyalty_points, points)
		.set(customer.modified, now_datetime())
		.where(customer.loyalty_points != points)
		.run()
	)


def _earn_points(invoice, program):
	"""Earn on the company-currency total, which the tiers and redemptions are in."""
	total = _base_total(invoice)
	tier = _tier_for_total(program, _total_spent(invoice) + total)
	if not tier:
		return
	# As ERPNext: the factor is what one point costs, and part points are dropped.
	points = total / as_decimal(tier.collection_factor or 1)
	duration = program.expiry_duration
	expiry_date = add_days(getdate(invoice.posting_date), duration) if duration else None
	_insert_entry(invoice, int(points), expiry_date, tier.tier_name)


def _redeem_points(invoice, program):
	"""Take redeemed points from the soonest-expiring earned points first."""
	points = int(invoice.loyalty_points)
	for expiry_date, available in _live_balances(invoice.customer, program.name):
		used = min(points, available)
		_insert_entry(invoice, -used, expiry_date)
		points -= used
		if not points:
			break
	if points:
		frappe.throw(_("Customer {0} does not have enough loyalty points.").format(invoice.customer))
	_update_program_usage(program.name, 1)


def _reverse_original_points(invoice):
	if invoice.redeem_loyalty_points:
		_restore_points(invoice)
	else:
		_take_back_points(invoice)


def _restore_points(invoice):
	"""Put returned points back into the expiry dates the original redemption drew from."""
	points = -int(invoice.loyalty_points)
	for expiry_date, redeemed in _unrestored_redemptions(invoice):
		restored = min(points, redeemed)
		_insert_entry(invoice, restored, expiry_date)
		points -= restored
		if not points:
			break
	if points:
		frappe.throw(
			_("Invoice {0} did not redeem the points being returned.").format(invoice.return_against)
		)


def _unrestored_redemptions(invoice):
	"""Return (expiry date, points) the original redeemed and no return gave back, latest expiry first."""
	entry = frappe.qb.DocType(ENTRY)
	rows = (
		frappe.qb.from_(entry)
		.select(entry.expiry_date, Sum(entry.loyalty_points))
		.where(entry.invoice.isin([invoice.return_against, *_other_returns(invoice, pluck="name")]))
		.groupby(entry.expiry_date)
		.run()
	)
	redeemed = [(expiry_date, -int(points)) for expiry_date, points in rows if points < 0]
	return sorted(redeemed, key=lambda row: (row[0] is None, row[0] or date.min), reverse=True)


def _take_back_points(invoice):
	"""Take back the returned share of the points the original invoice earned."""
	earned = frappe.db.get_value(
		ENTRY,
		{"invoice": invoice.return_against, "loyalty_points": [">", 0]},
		["loyalty_points", "expiry_date"],
		as_dict=True,
	)
	original_total = frappe.db.get_value("Books Sales Invoice", invoice.return_against, "base_grand_total")
	if not earned or not original_total:
		return
	ratio = min(Decimal(1), _base_total(invoice) / abs(as_decimal(original_total)))
	taken_back = -_returned_points(invoice)
	points = min(int(_whole(as_decimal(earned.loyalty_points) * ratio)), earned.loyalty_points - taken_back)
	if points:
		_insert_entry(invoice, -points, earned.expiry_date)
		_validate_balance(invoice.customer, invoice.loyalty_program)


def _other_returns(invoice, **query):
	"""Query the other submitted returns against the same original invoice."""
	filters = {"return_against": invoice.return_against, "docstatus": 1}
	if invoice.name:
		filters["name"] = ["!=", invoice.name]
	return frappe.get_all(invoice.doctype, filters=filters, **query)


def _restored_points(invoice):
	rows = _other_returns(invoice, fields=[{"SUM": "loyalty_points", "as": "points"}])
	return -int(rows[0].points or 0)


def _returned_points(invoice):
	returns = _other_returns(invoice, pluck="name")
	if not returns:
		return 0
	rows = frappe.get_all(
		ENTRY, filters={"invoice": ["in", returns]}, fields=[{"SUM": "loyalty_points", "as": "points"}]
	)
	return int(rows[0].points or 0)


def _insert_entry(invoice, points, expiry_date, tier=None):
	frappe.get_doc(
		{
			"doctype": ENTRY,
			"loyalty_program": invoice.loyalty_program,
			"loyalty_program_tier": tier,
			"customer": invoice.customer,
			"invoice_type": invoice.doctype,
			"invoice": invoice.name,
			"loyalty_points": points,
			"purchase_amount": invoice.base_grand_total,
			"expiry_date": expiry_date,
			"posting_date": getdate(invoice.posting_date),
		}
	).insert(ignore_permissions=True)


def _live_balances(customer, loyalty_program):
	"""Return (expiry date, points) for live points, soonest expiry first."""
	entry = frappe.qb.DocType(ENTRY)
	rows = (
		frappe.qb.from_(entry)
		.select(entry.expiry_date, entry.loyalty_points)
		.where(entry.customer == customer)
		.where(entry.loyalty_program == loyalty_program)
		.where(_is_live(entry))
		.for_update()
		.run()
	)
	totals = defaultdict(int)
	for expiry_date, points in rows:
		totals[expiry_date] += int(points)
	balances = [(expiry_date, points) for expiry_date, points in totals.items() if points > 0]
	return sorted(balances, key=lambda row: (row[0] is None, row[0] or date.min))


def _validate_balance(customer, loyalty_program):
	if get_available_points(customer, loyalty_program, for_update=True) < 0:
		frappe.throw(_("Customer {0} has already redeemed these loyalty points.").format(customer))


def _is_live(entry, on_date=None):
	return entry.expiry_date.isnull() | (entry.expiry_date >= getdate(on_date or nowdate()))


def _lock_customer(customer):
	"""Run point changes of a customer one at a time; their point reads then lock too, to see the latest."""
	frappe.db.get_value("Books Customer", customer, "name", for_update=True)


def _whole(value):
	return as_decimal(value).quantize(Decimal("1"), rounding=ROUND_HALF_UP)


def _base_total(invoice):
	return abs(as_decimal(invoice.base_grand_total))


def _total_spent(invoice):
	"""The customer's company-currency spend under the program before this invoice, net of returns. A
	locking read, under the customer's lock, also sees the sales committed after this request's first read."""
	filters = {
		"customer": invoice.customer,
		"loyalty_program": invoice.loyalty_program,
		"docstatus": 1,
		"posting_date": ["<=", invoice.posting_date],
		"name": ["!=", invoice.name],
	}
	query = frappe.qb.get_query(
		invoice.doctype, fields=["base_grand_total"], filters=filters, for_update=True
	)
	return sum_decimal(row.base_grand_total for row in query.run(as_dict=True))


def _tier_for_total(program, total):
	eligible = [row for row in program.collection_rules if as_decimal(row.min_spent) <= total]
	return max(eligible, key=lambda row: as_decimal(row.min_spent), default=None)


def _is_active(program, on_date):
	on_date = getdate(on_date)
	return bool(program.is_enabled) and getdate(program.from_date) <= on_date <= getdate(program.to_date)


def _validate_redeemable(program, on_date):
	if not program.is_enabled:
		frappe.throw(_("Loyalty program {0} is disabled.").format(program.name))
	if not _is_active(program, on_date):
		frappe.throw(_("Loyalty program {0} is not active on the invoice date.").format(program.name))
	if program.maximum_use and program.used >= program.maximum_use:
		frappe.throw(_("Loyalty program {0} has reached its usage limit.").format(program.name))


def _update_program_usage(program_name, delta):
	program = frappe.db.get_value(
		"Books Loyalty Program",
		program_name,
		["used", "maximum_use", "is_enabled", "to_date"],
		as_dict=True,
		for_update=True,
	)
	program.used += delta
	if program.used < 0 or (delta > 0 and program.maximum_use and program.used > program.maximum_use):
		frappe.throw(_("Loyalty program {0} usage is out of range.").format(program_name))
	if delta > 0 and program.maximum_use and program.used == program.maximum_use:
		program.is_enabled = 0
	values = {"used": program.used, "is_enabled": program.is_enabled, "status": program_status(program)}
	frappe.db.set_value("Books Loyalty Program", program_name, values)
