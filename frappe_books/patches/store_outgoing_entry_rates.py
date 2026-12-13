import frappe
from frappe.query_builder.functions import Round

from frappe_books.accounting.money import RATE_PRECISION


def execute():
	"""Give each outgoing stock ledger entry saved before entries kept the rate stock left at the rate of
	its value, which transfers and returns took it at until then."""
	entry = frappe.qb.DocType("Books Stock Ledger Entry")
	(
		frappe.qb.update(entry)
		.set(entry.incoming_rate, Round(entry.stock_value_difference / entry.actual_qty, RATE_PRECISION))
		.where(entry.actual_qty < 0)
	).run()
