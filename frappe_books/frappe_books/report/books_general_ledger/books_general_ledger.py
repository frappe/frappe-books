from frappe_books.reports import general_ledger
from frappe_books.reports.filters import get_last_year_dates, validate_date_range


def execute(filters=None):
	validate_date_range(filters)
	return general_ledger.get_columns(filters), general_ledger.get_data(filters)


def get_default_filters():
	return get_last_year_dates()
