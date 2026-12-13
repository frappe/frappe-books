import csv
import json
from io import StringIO

import frappe
from frappe.tests import IntegrationTestCase

from frappe_books.reports.export import export_report
from frappe_books.tests.accounting import ensure_user, make_account, make_item, unique_name
from frappe_books.tests.test_valuation import move

FILTERS = {"from_date": "2047-01-01", "to_date": "2047-01-31", "group_by": "none"}
EXPORT_USER = "books-report-export-reader@example.com"


class IntegrationTestReportExport(IntegrationTestCase):
	def setUp(self):
		self.cash = make_account("Export Cash")
		self.cash_entry(debit=12.5)
		frappe.db.set_default("float_precision", "3")

	def cash_entry(self, debit=0, credit=0, posting_date="2047-01-05"):
		frappe.get_doc(
			{
				"doctype": "Books GL Entry",
				"posting_date": posting_date,
				"account": self.cash.name,
				"debit": debit,
				"credit": credit,
				"voucher_type": "Books Journal Entry",
				"voucher_no": unique_name("JV"),
			}
		).insert(ignore_links=True)

	def test_a_report_file_gives_amounts_to_the_currency_precision_and_types_by_label(self):
		filters = {**FILTERS, "account": self.cash.name, "voucher_type": "Books Journal Entry"}

		with self.change_settings("System Settings", currency_precision="0"):
			data = json.loads(export_report("Books General Ledger", filters, "json", "general-ledger"))
			lines = list(csv.reader(StringIO(export_report("Books General Ledger", filters, "csv"))))
		party_filters = {**FILTERS, "party_type": "Books Customer"}
		party_data = json.loads(export_report("Books General Ledger", party_filters, "json"))

		entry = next(row for row in data["rows"] if row["Ref Type"] == "Journal Entry")
		self.assertEqual((entry["Debit"], data["filters"]["voucher_type"]), ("13", "Journal Entry"))
		self.assertEqual(data["reportName"], "general-ledger")
		self.assertEqual(party_data["filters"]["party_type"], "Customer")
		header = lines[0]
		row = next(line for line in lines if "Journal Entry" in line)
		self.assertEqual(row[header.index("Debit")], "13")

	def test_a_report_file_keeps_the_decimals_amounts_show_with(self):
		filters = {**FILTERS, "account": self.cash.name}

		with self.change_settings("System Settings", currency_precision="2"):
			lines = list(csv.reader(StringIO(export_report("Books General Ledger", filters, "csv"))))

		self.assertIn("12.50", next(line for line in lines if "Journal Entry" in line))

	def test_a_csv_file_writes_negative_amounts_as_numbers(self):
		self.cash_entry(credit=20, posting_date="2047-01-06")
		filters = {**FILTERS, "account": self.cash.name, "ascending": 1}

		with self.change_settings("System Settings", currency_precision="2"):
			csv_file = export_report("Books General Ledger", filters, "csv")

		self.assertIn(",-7.50,", csv_file)
		self.assertNotIn("'-", csv_file)

	def test_a_json_file_writes_small_decimals_in_fixed_point(self):
		filters = {**FILTERS, "account": self.cash.name}

		with self.change_settings("System Settings", currency_precision="7"):
			self.cash_entry(debit=0.0000001)
			data = json.loads(export_report("Books General Ledger", filters, "json"))

		self.assertIn("0.0000001", [row["Debit"] for row in data["rows"]])

	def test_only_a_user_who_may_export_the_report_gets_its_file(self):
		with self.set_user(ensure_user(EXPORT_USER, "Books User")):
			self.assertRaises(frappe.PermissionError, export_report, "Books General Ledger", FILTERS, "csv")

	def test_a_gstr_file_needs_the_company_gstin(self):
		frappe.db.set_single_value("Books Accounting Settings", "gstin", None)
		filters = {**FILTERS, "transfer_type": "B2B"}

		self.assertRaisesRegex(
			frappe.ValidationError, "Please set GSTIN", export_report, "Books GSTR-1", filters, "csv"
		)

	def test_a_stock_report_file_gives_rates_to_their_column_precision(self):
		income = make_account("Export Income", root_type="Income")
		received = make_account("Export Received", root_type="Liability")
		item = make_item(income.name, received.name, is_stock_item=1).name
		move(item, "Material Receipt", 1000, "0.012345679")
		filters = {"item_code": item}

		for report, label in (
			("Books Stock Ledger", "Valuation Rate"),
			("Books Stock Balance", "Valuation rate"),
		):
			with self.subTest(report=report):
				data = json.loads(export_report(report, filters, "json"))
				lines = list(csv.reader(StringIO(export_report(report, filters, "csv"))))
				# 1000 at 0.012345679 is worth 12.35, or 0.01235 each.
				self.assertEqual(data["rows"][0][label], "0.012350000")
				self.assertEqual(lines[1][lines[0].index(label)], "0.012350000")
