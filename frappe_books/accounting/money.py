"""Decimal helpers for consistent accounting calculations across databases."""

from decimal import ROUND_HALF_UP, Context, Decimal

import frappe
from frappe import _
from frappe.utils import fmt_money

from frappe_books.currency import smallest_unit

# Frappe stores numbers as decimal(21,9), which holds 12 digits before the point.
NUMBER_LIMIT = Decimal(10) ** 12
NUMBER_FIELDTYPES = ("Currency", "Float", "Percent")
# Enough digits to round any number a float holds, so a number too large to store fails its size check
# with a message, not its rounding.
ROUNDING_CONTEXT = Context(prec=400)
# Rate fields store a rate per unit to 9 decimals, as it can be less than the smallest currency unit.
RATE_PRECISION = 9
RATE_UNIT = Decimal(1).scaleb(-RATE_PRECISION)


def as_decimal(value=0) -> Decimal:
	return Decimal(str(value or 0))


def sum_decimal(values) -> Decimal:
	return sum((as_decimal(value) for value in values), Decimal(0))


def in_invoice_currency(invoice, amount) -> Decimal:
	"""Convert a company-currency rate or rule value to the invoice currency, unrounded as a rate per unit."""
	return as_decimal(amount) / as_decimal(invoice.conversion_rate or 1)


def rounded(value, currency=None) -> Decimal:
	"""Round to the smallest unit of `currency`, or of the company currency."""
	return _quantized(value, currency_unit(currency))


def rate_rounded(value) -> Decimal:
	"""Round a rate per unit to the precision of the rate fields."""
	return _quantized(value, RATE_UNIT)


def field_rounded(doc, fieldname, value) -> Decimal:
	"""Round to the precision of `doc`'s field, as it is stored."""
	return _quantized(value, Decimal(1).scaleb(-doc.precision(fieldname)))


def _quantized(value, unit) -> Decimal:
	return as_decimal(value).quantize(unit, rounding=ROUND_HALF_UP, context=ROUNDING_CONTEXT)


def currency_unit(currency=None) -> Decimal:
	return smallest_unit(currency or company_currency())


def company_currency() -> str:
	currency = frappe.db.get_single_value("System Settings", "currency")
	if not currency:
		frappe.throw(_("Set the company currency in System Settings."))
	return currency


def plain_number(value) -> str:
	"""Write a number without trailing zeros or an exponent, e.g. 2 or 2.5."""
	return format(as_decimal(value).normalize(), "f")


def format_money(value, currency=None) -> str:
	"""Write an amount as the company shows money, e.g. ₹ 1,000.00."""
	return fmt_money(value, currency=currency or company_currency())


def validate_number_sizes(doc):
	"""Throw, before the database would, when a row or document number is too large to store; rows first,
	as their numbers make the totals."""
	for row in (*doc.get_all_children(), doc):
		for df in row.meta.get("fields", {"fieldtype": ("in", NUMBER_FIELDTYPES)}):
			if abs(as_decimal(row.get(df.fieldname))) >= NUMBER_LIMIT:
				label = _(df.label)
				if row.get("parentfield"):
					label = _("Row #{0}: {1}").format(row.idx, label)
				frappe.throw(_("{0} is too large.").format(label))
