"""Factories used by accounting integration tests."""

from contextlib import contextmanager

import frappe
from frappe.tests import change_settings
from frappe.utils import flt, now_datetime

from frappe_books.accounting.money import company_currency
from frappe_books.inventory.availability import get_stock_quantities
from frappe_books.settings import FEATURES


def enable_features():
	"""Turn every feature switch on for the test site; a switch's own tests turn it off."""
	for fieldname, settings in FEATURES.items():
		frappe.db.set_single_value(settings, fieldname, 1)


def set_default_inventory_accounts():
	"""Give stock movements the ledger accounts the setup wizard sets, as test sites skip it."""
	settings = frappe.get_single("Books Inventory Settings")
	frappe.db.set_single_value(
		"Books Inventory Settings",
		{
			"stock_in_hand": settings.stock_in_hand
			or make_account("Stock In Hand", account_type="Stock").name,
			"stock_adjustment": settings.stock_adjustment
			or make_account("Stock Adjustment", root_type="Expense", account_type="Stock Adjustment").name,
		},
	)


def make_account(label, root_type="Asset", **values):
	if not values.get("is_group"):
		values.setdefault("parent_books_account", root_group(root_type))
	return frappe.get_doc(
		{
			"doctype": "Books Account",
			"account_name": unique_name(label),
			"root_type": root_type,
			**values,
		}
	).insert()


def root_group(root_type):
	"""Return the test root group of a root type, as ledger accounts need a parent group."""
	name = f"Test {root_type}"
	if not frappe.db.exists("Books Account", name):
		values = {"account_name": name, "root_type": root_type, "is_group": 1}
		frappe.get_doc({"doctype": "Books Account", **values}).insert()
	return name


def make_party(default_account, role="Customer", **values):
	return frappe.get_doc(
		{
			"doctype": "Books Party",
			"name": unique_name("Test Party"),
			"role": role,
			"default_account": default_account,
			**values,
		}
	).insert()


def foreign_currency():
	"""Return a currency other than the company's."""
	return "EUR" if company_currency() == "USD" else "USD"


def make_item(income_account, expense_account, tax=None, **values):
	return frappe.get_doc(
		{
			"doctype": "Books Item",
			"name": unique_name("Test Item"),
			"item_code": unique_name("ITEM"),
			"item_usage": "Both",
			"unit": "Unit",
			"income_account": income_account,
			"expense_account": expense_account,
			"tax": tax,
			**values,
		}
	).insert()


def make_tax(account, rate=10):
	return frappe.get_doc(
		{
			"doctype": "Books Tax",
			"name": unique_name("Test Tax"),
			"details": [{"account": account, "rate": rate}],
		}
	).insert()


def make_invoice(doctype, party, account, item, item_account, **values):
	return frappe.get_doc(
		{
			"doctype": doctype,
			"party": party,
			"account": account,
			"date": now_datetime(),
			"items": [
				{
					"item": item,
					"account": item_account,
					"rate": 100,
					"quantity": 2,
					"item_discount_percent": 10,
				}
			],
			**values,
		}
	).insert()


def ledger_entries(voucher_type, voucher_no):
	return frappe.get_all(
		"Books Ledger Entry",
		filters={"voucher_type": voucher_type, "voucher_no": voucher_no},
		fields=["account", "debit", "credit", "reverted", "reverts"],
		order_by="creation asc",
	)


def post_purchase_as_before_net_rows(invoice):
	"""Rewrite a submitted purchase's ledger as purchases posted before rows posted net: its row before its
	discount, which posts on its own."""
	[row] = invoice.items
	entry = frappe.get_doc("Books Ledger Entry", {"voucher_no": invoice.name, "account": row.account})
	entry.db_set("debit", row.amount)
	discount = frappe.copy_doc(entry)
	account = frappe.db.get_single_value("Books Accounting Settings", "discount_account")
	discount.update({"account": account, "debit": 0, "credit": row.amount - row.item_discounted_total})
	discount.insert(ignore_permissions=True)


def restored_company_settings():
	"""Restore the System Settings a Books setup changes, so cached defaults stay right."""
	settings = frappe.get_single("System Settings")
	fields = ("country", "currency", "currency_precision")
	return change_settings("System Settings", {field: settings.get(field) for field in fields})


@contextmanager
def company_currency_set(currency):
	"""Use another company currency for a test, though the class's earlier tests left ledger entries."""
	previous = company_currency()
	_save_company_currency(currency)
	try:
		yield
	finally:
		_save_company_currency(previous)


def _save_company_currency(currency):
	settings = frappe.get_single("System Settings")
	settings.currency = currency
	# The rule that keeps the currency once the ledger has entries runs on validate.
	settings.flags.ignore_validate = True
	settings.save(ignore_permissions=True)


def ensure_user(email, *roles):
	if not frappe.db.exists("User", email):
		frappe.get_doc(
			{
				"doctype": "User",
				"email": email,
				"first_name": email.split("@")[0],
				"send_welcome_email": 0,
				"roles": [{"role": role} for role in roles],
			}
		).insert(ignore_permissions=True)
	return email


def set_inventory_accounts(stock, received, cogs):
	frappe.db.set_single_value(
		"Books Inventory Settings",
		{"stock_in_hand": stock, "stock_received_but_not_billed": received, "cost_of_goods_sold": cogs},
	)


def stock_quantity(item, location):
	return sum(flt(row.quantity) for row in get_stock_quantities(location, [item]))


def make_number_series(reference_type):
	prefix = f"{reference_type[:4].upper()}-{frappe.generate_hash(length=6)}-"
	return (
		frappe.get_doc(
			{
				"doctype": "Books Number Series",
				"name": prefix,
				"start": 1,
				"pad_zeros": 3,
				"reference_type": reference_type,
			}
		)
		.insert()
		.name
	)


def unique_name(label):
	return f"{label} {frappe.generate_hash(length=8)}"
