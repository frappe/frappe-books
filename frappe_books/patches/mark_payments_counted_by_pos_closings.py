import frappe
from pypika.terms import Bracket

from frappe_books.commerce.pos import pos_payment_names


def execute():
	"""Mark the POS payments each submitted closing counted, by the rule closings used before they marked
	them: the cashier's submitted payments made from the shift's start to its end."""
	payment = frappe.qb.DocType("Books Payment")
	closing = frappe.qb.DocType("Books Pos Closing Shift")
	opening = frappe.qb.DocType("Books Pos Opening Shift")
	counted_by = (
		frappe.qb.from_(closing)
		.join(opening)
		.on(opening.name == closing.opening_shift)
		.select(closing.name)
		.where(
			(closing.docstatus == 1)
			& (opening.owner == payment.owner)
			& payment.creation[opening.opening_date : closing.closing_date]
		)
		.limit(1)
	)
	(
		frappe.qb.update(payment)
		.set(payment.pos_closing_shift, Bracket(counted_by))
		.where(
			(payment.docstatus == 1)
			& payment.pos_closing_shift.isnull()
			& payment.name.isin(pos_payment_names())
		)
		.run()
	)
