"""Report files, which the server makes for users who may export the report."""

import json
from decimal import ROUND_HALF_UP, Decimal

import frappe
from frappe import _
from frappe.desk.query_report import run
from frappe.utils import cint, now_datetime
from frappe.utils.csvutils import to_csv

import frappe_books
from frappe_books.accounting.money import as_decimal
from frappe_books.frappe_books.doctype.books_system_settings.books_system_settings import (
	get_display_precision,
)
from frappe_books.reports.gstr_json import GSTR_REPORTS, validate_gstin_set

# Columns and filters that hold a doctype, which a file names as the report shows it, e.g. `Sales Invoice`.
REFERENCE_FIELDNAMES = ("voucher_type", "party_type")


@frappe.whitelist(methods=["POST"])
def export_report(report_name: str, filters: dict, file_format: str, title: str | None = None) -> str:
	"""Return the rows the report shows for `filters` as a CSV or JSON file.

	As Desk's report export, the user must be able to export the report's doctype.
	"""
	if file_format not in ("csv", "json"):
		frappe.throw(_("Reports export as CSV or JSON."))
	frappe.permissions.can_export(
		frappe.get_cached_value("Report", report_name, "ref_doctype"), raise_exception=True
	)
	if report_name in GSTR_REPORTS:
		validate_gstin_set()
	result = run(report_name, filters=filters, ignore_prepared_report=True)
	columns = [column for column in result["columns"] if not column.get("hidden")]
	if file_format == "csv":
		return _csv(columns, result["result"])
	return _json(columns, result["result"], filters, title or report_name)


def _csv(columns, rows):
	"""A header of labels, then a line for each row; a blank row separates groups."""
	precisions = _precisions()
	lines = [[column["label"] for column in columns]]
	lines += [
		[_value(column, row.get(column["fieldname"]), precisions) for column in columns] for row in rows
	]
	return to_csv(lines)


def _json(columns, rows, filters, title):
	precisions = _precisions()
	return json.dumps(
		{
			"columns": [{"fieldname": column["fieldname"], "label": column["label"]} for column in columns],
			"rows": [
				{
					column["label"]: _value(column, row.get(column["fieldname"]), precisions)
					for column in columns
				}
				for row in rows
				if row
			],
			"filters": {
				key: _reference(value) if key in REFERENCE_FIELDNAMES else str(value)
				for key, value in frappe.parse_json(filters).items()
				if value is not None
			},
			"timestamp": now_datetime().isoformat(),
			"reportName": title,
			"softwareName": "Frappe Books",
			"softwareVersion": frappe_books.__version__,
		},
		default=_json_value,
	)


def _json_value(value):
	"""Decimals as fixed-point text, e.g. `0.0000001`, not `1E-7`."""
	return f"{value:f}" if isinstance(value, Decimal) else str(value)


def _precisions():
	"""Floats take the system float precision; other numbers the precision amounts show with."""
	float_precision = cint(frappe.db.get_default("float_precision")) or 3
	return {"Float": float_precision, None: get_display_precision()}


def _value(column, value, precisions):
	"""A cell as a file holds it: numbers to their precision without zero decimals, doctypes by label.

	Numbers stay numbers, so a CSV does not escape a negative one as text.
	"""
	if value is None:
		return ""
	if column["fieldname"] in REFERENCE_FIELDNAMES:
		return _reference(value)
	if isinstance(value, int | float | Decimal) and not isinstance(value, bool):
		precision = column.get("precision", precisions.get(column.get("fieldtype"), precisions[None]))
		# Half away from zero, as the Books app rounds; adding 0 turns -0 into 0.
		number = as_decimal(value).quantize(Decimal(10) ** -precision, ROUND_HALF_UP) + 0
		whole = number.to_integral_value()
		return whole if number == whole else number
	return str(value)


def _reference(doctype):
	"""A doctype as /books labels it, e.g. `Sales Invoice` for `Books Sales Invoice`."""
	return _(str(doctype).removeprefix("Books "))
