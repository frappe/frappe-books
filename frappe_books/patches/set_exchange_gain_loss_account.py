import frappe

from frappe_books.coa import ensure_default_account
from frappe_books.company import default_company
from frappe_books.setup_service import DEFAULT_ACCOUNTS


def execute():
	"""Give a set up company the exchange gain or loss ledger setup now gives, made under expenses when the
	chart has none."""
	company = default_company()
	if not company or frappe.db.get_value("Books Company", company, "exchange_gain_loss_account"):
		return
	if not frappe.db.exists("Books Account", {"root_type": "Expense", "parent_account": ("is", "not set")}):
		return
	account = ensure_default_account([], DEFAULT_ACCOUNTS["exchange_gain_loss"])
	if frappe.db.get_value("Books Account", account, ["is_group", "root_type"]) == (0, "Expense"):
		frappe.db.set_value("Books Company", company, "exchange_gain_loss_account", account)
