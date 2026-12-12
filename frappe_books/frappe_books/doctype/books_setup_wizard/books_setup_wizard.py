# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from datetime import date

import frappe
from frappe import _
from frappe.geo.country_info import get_country_info
from frappe.model.document import Document
from frappe.utils import add_days, add_years, getdate, momentjs, validate_time_zone

from frappe_books.coa import chart_options, load_chart, validate_bank_name
from frappe_books.currency import is_currency_code
from frappe_books.dates import validate_fiscal_year
from frappe_books.permissions import check_preview_permission
from frappe_books.settings import validate_logo
from frappe_books.setup_service import get_books_country_info, run_setup, setup_account_names


class BooksSetupWizard(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		bank_name: DF.Data
		chart_of_accounts: DF.Autocomplete
		company_name: DF.Data
		country: DF.Link
		currency: DF.Link
		email: DF.Data
		fiscal_year_end: DF.Date
		fiscal_year_start: DF.Date
		fullname: DF.Data
		logo: DF.AttachImage | None
		time_zone: DF.Data | None
	# end: auto-generated types

	def before_validate(self):
		# The bank ledger takes this name, which Frappe trims.
		self.bank_name = (self.bank_name or "").strip() or None
		self.set_country_defaults()
		if not self.time_zone and self.country:
			# Frappe's setup wizard also starts from the country's first time zone.
			time_zones = sorted(get_country_info(self.country).get("timezones") or [])
			self.time_zone = time_zones[0] if time_zones else None
		if self.time_zone:
			# Browsers and Frappe's country data may use an old alias, e.g. Asia/Calcutta.
			self.time_zone = momentjs.data["links"].get(self.time_zone, self.time_zone)

	@frappe.whitelist()
	def preview(self):
		"""Fill what a save would take from the country, without saving, for the form to show it."""
		check_preview_permission(self)
		self.set_country_defaults()

	def set_country_defaults(self):
		"""Suggest the country's currency, chart and fiscal year; each date also follows the other."""
		country_info = get_country_info(self.country)
		info = get_books_country_info().get(self.country) or {}
		self.currency = self.currency or get_country_currency(country_info)
		self.chart_of_accounts = self.chart_of_accounts or get_country_chart(country_info.get("code"))
		country_start, country_end = get_country_fiscal_year(info)
		self.fiscal_year_start = self.fiscal_year_start or country_start
		if not self.fiscal_year_start and self.fiscal_year_end:
			self.fiscal_year_start = add_days(add_years(self.fiscal_year_end, -1), 1)
		self.fiscal_year_end = self.fiscal_year_end or country_end
		if not self.fiscal_year_end and self.fiscal_year_start:
			self.fiscal_year_end = add_days(add_years(self.fiscal_year_start, 1), -1)

	def validate(self):
		validate_logo(self)
		validate_fiscal_year(self.fiscal_year_start, self.fiscal_year_end)
		if self.currency and not is_currency_code(self.currency):
			frappe.throw(
				_(
					"Currency {0} is not a three-letter ISO 4217 code, such as AOA. Select another currency."
				).format(self.currency)
			)
		if self.time_zone:
			validate_time_zone(self.time_zone)
		if self.bank_name and self.chart_of_accounts:
			chart = load_chart(self.chart_of_accounts)
			setup_names = setup_account_names(self.country, self.chart_of_accounts, chart)
			validate_bank_name(self.bank_name, chart, setup_names)


def get_country_currency(info: dict) -> str | None:
	currency = info.get("currency") or ""
	if is_currency_code(currency) and frappe.db.exists("Currency", currency):
		return currency
	return None


def get_country_chart(code: str | None) -> str | None:
	"""The country's chart in the user's language, else the standard chart."""
	if not code:
		return None
	language = (frappe.local.lang or "en").lower().replace("_", "-").split("-")[0]
	charts = chart_options()
	chart = next(
		(
			chart
			for chart in charts
			if chart["country_code"] == code and chart["language"] in (None, language)
		),
		charts[0],
	)
	return chart["name"]


def get_country_fiscal_year(info: dict) -> tuple[date | None, date | None]:
	"""The country's fiscal year that holds today, from the month and day it starts on."""
	if not info.get("fiscal_year_start"):
		return None, None
	today = getdate()
	month, day = (int(part) for part in info["fiscal_year_start"].split("-"))
	start = date(today.year, month, day)
	if start > today:
		start = date(today.year - 1, month, day)
	return start, add_days(add_years(start, 1), -1)


@frappe.whitelist(methods=["POST"])
def complete_setup() -> dict:
	"""Set up the company from the saved wizard values, once."""
	# Frappe's own setup, which this completes, is for System Managers only.
	frappe.only_for("System Manager")
	wizard = frappe.get_single("Books Setup Wizard")
	wizard.check_permission("write")
	if frappe.db.get_single_value("Books Accounting Settings", "setup_complete"):
		frappe.throw(_("Frappe Books setup is already complete."))
	wizard.save()
	result = run_setup(wizard)
	frappe.msgprint(_("Frappe Books setup is complete."), alert=True)
	return result
