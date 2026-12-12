from frappe_books.reports import stock
from frappe_books.reports.filters import get_last_year_dates, validate_date_range


def execute(filters=None):
	validate_date_range(filters)
	return stock.get_balance_columns(filters), stock.get_balance_data(filters)


def get_default_filters():
	return get_last_year_dates()
