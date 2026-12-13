"""Set up a Books company on the current Frappe site."""

import json
from functools import cache

import frappe
from frappe import _
from frappe.desk.page.setup_wizard.setup_wizard import setup_complete

from frappe_books.coa import (
	DISCOUNT_ACCOUNT,
	chart_default_names,
	ensure_bank_account,
	ensure_cash_account,
	ensure_chart,
	ensure_discount_account,
	find_ledger_account,
	load_chart,
	made_bank_group,
	made_cash_account,
)
from frappe_books.currency import currency_precision
from frappe_books.formats import books_date_format
from frappe_books.regional import ensure_regional_records, regional_account_names
from frappe_books.series import NUMBER_SERIES
from frappe_books.settings import is_public_image, update_frappe_settings


def setup_account_names(country, chart) -> tuple[str, ...]:
	"""The accounts setup makes besides the chart's, so the bank ledger cannot take their names."""
	return (
		DISCOUNT_ACCOUNT,
		*made_bank_group(chart),
		*made_cash_account(chart),
		*regional_account_names(country),
	)


def run_setup(wizard):
	complete_site_setup(wizard)
	chart = load_chart(wizard.chart_of_accounts)
	ensure_chart(chart)
	ensure_regional_records(wizard.country)
	bank_account = ensure_bank_account(wizard.bank_name, chart, wizard.country)
	discount_account = ensure_discount_account(chart)
	enable_currency(wizard.currency)
	names = chart_default_names(wizard.chart_of_accounts)
	accounts = {**default_accounts(chart, names), "cash": ensure_cash_account(chart)}
	_update_accounting_settings(wizard, discount_account, accounts)
	_update_books_system_settings(wizard)
	_update_print_settings(wizard)
	_update_inventory_settings(accounts)
	_update_pos_settings(accounts)
	_update_payment_methods(accounts["cash"], bank_account)
	_update_defaults()
	return {"setup_complete": True, "bank_account": bank_account}


def complete_site_setup(wizard):
	"""Frappe's setup sets System Settings: country, currency, time zone and formats.

	On a site Frappe has set up already, only the company country and currency change.
	Either way, the currency precision becomes that of the company currency.
	"""
	if not frappe.is_setup_complete():
		complete_frappe_setup(wizard.country, wizard.currency, wizard.time_zone)
	update_frappe_settings(
		"System Settings",
		{
			"country": wizard.country,
			"currency": wizard.currency,
			"currency_precision": str(currency_precision(wizard.currency)),
		},
	)


def complete_frappe_setup(country, currency, time_zone):
	"""Run Frappe's setup with the wizard's region, unless an app needs the desk wizard's input."""
	frappe.only_for("System Manager")
	if frappe.get_hooks("setup_wizard_stages") or frappe.get_hooks("setup_wizard_complete"):
		frappe.throw(_("This site's setup must run through the built-in wizard."))
	setup_complete({"country": country, "currency": currency, "timezone": time_zone, "language": "English"})


def enable_currency(currency):
	"""Frappe offers only enabled currencies in Link searches and in the boot /books formats with."""
	doc = frappe.get_doc("Currency", currency)
	if not doc.enabled:
		doc.enabled = 1
		# Saving clears the cached boots, so the next page load has the currency.
		doc.save()


def default_accounts(chart, names=None):
	"""Pick the chart's ledger accounts for settings by name first, then by account type.

	`names` holds the ledgers the chart names, as `{"receivable": ..., "payable": ...}`.
	"""
	names = names or {}
	return {
		"write_off": find_ledger_account(chart, ["Write Off"]),
		"round_off": find_ledger_account(chart, ["Rounded Off", "Round Off"]),
		"receivable": find_ledger_account(chart, [names.get("receivable"), "Debtors"], "Receivable"),
		"payable": find_ledger_account(chart, [names.get("payable"), "Creditors"], "Payable"),
		"stock_in_hand": find_ledger_account(chart, ["Stock In Hand"], "Stock"),
		"stock_received_but_not_billed": find_ledger_account(
			chart, ["Stock Received But Not Billed"], "Stock Received But Not Billed"
		),
		"cost_of_goods_sold": find_ledger_account(chart, ["Cost of Goods Sold"], "Cost of Goods Sold"),
		"stock_adjustment": find_ledger_account(chart, ["Stock Adjustment"], "Stock Adjustment"),
	}


def _update_accounting_settings(wizard, discount_account, accounts):
	settings = frappe.get_single("Books Accounting Settings")
	settings.update(
		{
			"fullname": wizard.fullname,
			"company_name": wizard.company_name,
			"bank_name": wizard.bank_name,
			"email": wizard.email,
			"write_off_account": accounts["write_off"],
			"round_off_account": accounts["round_off"],
			"default_receivable_account": accounts["receivable"],
			"default_payable_account": accounts["payable"],
			"discount_account": discount_account,
			"fiscal_year_start": wizard.fiscal_year_start,
			"fiscal_year_end": wizard.fiscal_year_end,
		}
	)
	settings.save(ignore_permissions=True)
	# The settings refuse to change it, so it stays set once the setup is done.
	frappe.db.set_single_value("Books Accounting Settings", "setup_complete", 1)


def _update_print_settings(wizard):
	# A logo saved before Books checked it may not be an uploaded public image; setup leaves it out.
	logo = wizard.logo if is_public_image(wizard.logo) else None
	settings = frappe.get_single("Books Print Settings")
	settings.update(
		{
			"logo": logo,
			"company_name": wizard.company_name,
			"email": wizard.email,
			"display_logo": bool(logo),
		}
	)
	settings.save(ignore_permissions=True)


@cache
def get_books_country_info() -> dict:
	"""The fiscal years and locales Frappe's country data lacks, by Frappe country name."""
	path = frappe.get_app_path("frappe_books", "data", "country_info.json")
	with open(path) as file:
		return json.load(file)


def _update_books_system_settings(wizard):
	"""Format dates and numbers as the company country does, in /books and in Frappe."""
	settings = frappe.get_single("Books System Settings")
	settings.locale = get_books_country_info().get(wizard.country, {}).get("locale") or "en-US"
	if date_format := frappe.db.get_value("Country", wizard.country, "date_format"):
		settings.date_format = books_date_format(date_format)
	settings.save(ignore_permissions=True)
	settings.update_frappe_formats()


def _update_inventory_settings(accounts):
	settings = frappe.get_single("Books Inventory Settings")
	settings.update(
		{
			"default_location": "Stores",
			"stock_in_hand": accounts["stock_in_hand"],
			"stock_received_but_not_billed": accounts["stock_received_but_not_billed"],
			"cost_of_goods_sold": accounts["cost_of_goods_sold"],
			"stock_adjustment": accounts["stock_adjustment"],
		}
	)
	settings.save(ignore_permissions=True)


def _update_pos_settings(accounts):
	settings = frappe.get_single("Books Pos Settings")
	settings.update(
		{
			"inventory": "Stores",
			"cash_account": accounts["cash"],
			"write_off_account": accounts["write_off"],
			"default_account": accounts["receivable"],
		}
	)
	settings.save(ignore_permissions=True)


def _update_payment_methods(cash_account, bank_account):
	"""Receipts by the seeded methods default to the company's cash and bank accounts."""
	for method, account in (("Cash", cash_account), ("Bank", bank_account)):
		frappe.db.set_value("Books Payment Method", method, "account", account, update_modified=False)


def _update_defaults():
	"""Set the default number series.

	Payment accounts and stock locations stay empty, so invoices do not pay or move stock on submit unasked.
	"""
	defaults = frappe.get_single("Books Defaults")
	defaults.update({field: prefix for prefix, _type, field in NUMBER_SERIES.values() if field})
	defaults.save(ignore_permissions=True)
