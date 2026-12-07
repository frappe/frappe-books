"""Currency precision from CLDR, which Frappe's Currency number formats do not match for every currency, and exchange rates."""

import datetime
import re
from decimal import Decimal

import frappe
from babel.numbers import get_currency_precision
from frappe.utils import flt, get_request_session, getdate
from requests.exceptions import RequestException

RATES_URL = "https://api.vatcomply.com/rates"
RATE_CACHE_SECONDS = 24 * 60 * 60
RATE_RETRY_SECONDS = 10 * 60


def is_currency_code(currency: str) -> bool:
	"""Books counts money in ISO 4217 codes; Frappe's data may hold a symbol, like Angola's KZ on v16."""
	return bool(re.fullmatch("[A-Z]{3}", currency))


def currency_precision(currency: str) -> int:
	return get_currency_precision(currency)


def smallest_unit(currency: str) -> Decimal:
	return Decimal(1).scaleb(-currency_precision(currency))


@frappe.whitelist()
def get_exchange_rate(from_currency: str, to_currency: str, date: str | None = None) -> float | None:
	return exchange_rate(from_currency, to_currency, date)


def exchange_rate(
	from_currency: str, to_currency: str, date: str | datetime.date | None = None
) -> float | None:
	"""Return the rate on `date` from a public rates service, or None when it has none.

	Only the currency codes and the date leave the server.
	"""
	date = getdate(date)
	key = f"books_exchange_rate:{date}:{from_currency}:{to_currency}"
	rate = frappe.cache.get_value(key, expires=True)
	if rate is None:
		rate = _fetch_exchange_rate(from_currency, to_currency, date)
		# A failed fetch is retried after a few minutes, not on every invoice edit.
		frappe.cache.set_value(key, rate, expires_in_sec=RATE_CACHE_SECONDS if rate else RATE_RETRY_SECONDS)
	return rate or None


def _fetch_exchange_rate(from_currency, to_currency, date) -> float:
	params = {"date": str(date), "base": from_currency, "symbols": to_currency}
	# v16's make_get_request takes no timeout, so the request uses Frappe's session directly.
	try:
		response = get_request_session().get(RATES_URL, params=params, timeout=5)
		response.raise_for_status()
		data = response.json()
	except (RequestException, ValueError):
		return 0.0
	rates = data.get("rates") if isinstance(data, dict) else None
	return max(flt((rates or {}).get(to_currency)), 0.0)
