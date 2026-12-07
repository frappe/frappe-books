from unittest.mock import patch

import frappe
from frappe import client
from frappe.api.v2 import count, read_doc
from frappe.desk.query_report import get_report_doc
from frappe.desk.search import search_link
from frappe.model.base_document import get_controller
from frappe.modules.utils import get_module_list
from frappe.permissions import add_user_permission
from frappe.tests import IntegrationTestCase

from frappe_books.linked_entries import get_linked_entries
from frappe_books.reports.dashboard import (
	get_cashflow,
	get_invoice_summary,
	get_profit_and_loss,
	get_top_expenses,
)
from frappe_books.reports.financial_statements import get_account_balances
from frappe_books.search import BooksSearch, build_search_index, search
from frappe_books.tests.accounting import (
	ensure_user,
	make_account,
	make_customer,
	make_invoice,
	make_item,
	make_item_default_sources,
	make_tax,
	make_warehouse,
	set_company_value,
	unique_name,
)

RIGHTS = ("read", "write", "create", "delete", "submit", "cancel", "amend")
FULL = {"read", "write", "create", "delete"}
FULL_SUBMIT = FULL | {"submit", "cancel", "amend"}
READ = {"read"}
NONE = set()
CREATE = {"read", "write", "create"}
SUBMIT = CREATE | {"submit", "cancel", "amend"}
# A cashier submits but never cancels; a return undoes a sale.
SELL = CREATE | {"submit"}
ROLES = ("System Manager", "Books Manager", "Books User", "Books Cashier")
# Rights of each role, in ROLES order
ROLE_MATRIX = {
	"Books Sales Invoice": (FULL_SUBMIT, FULL_SUBMIT, SUBMIT, SELL),
	"Books Purchase Invoice": (FULL_SUBMIT, FULL_SUBMIT, SUBMIT, NONE),
	"Books Quotation": (FULL_SUBMIT, FULL_SUBMIT, SUBMIT, NONE),
	"Books Payment Entry": (FULL_SUBMIT, FULL_SUBMIT, SUBMIT, READ),
	"Books Stock Entry": (FULL_SUBMIT, FULL_SUBMIT, SUBMIT, NONE),
	"Books Journal Entry": (FULL_SUBMIT, FULL_SUBMIT, NONE, NONE),
	"Books Customer": (FULL, FULL, FULL, CREATE),
	"Books Supplier": (FULL, FULL, FULL, NONE),
	"Books Item": (FULL, FULL, FULL, READ),
	"Address": (FULL, FULL, FULL, CREATE),
	"Contact": (FULL, FULL, FULL, CREATE),
	"Books Account": (FULL, FULL, NONE, NONE),
	"Books Item Tax Template": (FULL, FULL, READ, READ),
	"Books Defaults": (FULL, FULL, READ, READ),
	"Print Format": (FULL, READ, READ, READ),
	"Books Custom Form": (FULL, READ, READ, READ),
	"Books GL Entry": (READ, READ, NONE, NONE),
	"Books Stock Ledger Entry": (READ, READ, READ, READ),
	"Books Loyalty Point Entry": (READ, READ, READ, READ),
	"Books POS Opening Entry": (FULL_SUBMIT, FULL_SUBMIT, SUBMIT, SELL),
	"Books POS Closing Entry": (FULL_SUBMIT, FULL_SUBMIT, SUBMIT, SELL),
	"Books Item Enquiry": (FULL, FULL, FULL, CREATE),
}
FINANCIAL_REPORTS = (
	"Books General Ledger",
	"Books Profit and Loss",
	"Books Balance Sheet",
	"Books Trial Balance",
	"Books GSTR-1",
	"Books GSTR-2",
)

STOCK_REPORTS = ("Books Stock Ledger", "Books Stock Balance")
BOOKS_USER = "books-user-permissions@example.com"
MANAGER = "books-manager-permissions@example.com"
CASHIER = "books-cashier-permissions@example.com"
SYSTEM_MANAGER = "books-system-manager-permissions@example.com"
NO_ROLE_USER = "books-no-role-permissions@example.com"
# The DocTypes known to whitelist a preview, so an empty lookup cannot pass.
PREVIEWED_DOCTYPES = {
	"Books Sales Invoice",
	"Books Purchase Invoice",
	"Books Quotation",
	"Books Payment Entry",
	"Books Journal Entry",
	"Books Stock Entry",
	"Books Delivery Note",
	"Books Purchase Receipt",
	"Books Account",
	"Books Item",
	"Books Item Price",
	"Books Price List",
	"Books Pricing Rule",
	"Books Coupon Code",
	"Books Item Enquiry",
	"Books Custom Form",
	"Books Setup Wizard",
	"Books POS Opening Entry",
	"Books POS Closing Entry",
}


class IntegrationTestPermissions(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		for email, role in (
			(BOOKS_USER, "Books User"),
			(MANAGER, "Books Manager"),
			(CASHIER, "Books Cashier"),
			(SYSTEM_MANAGER, "System Manager"),
		):
			if not frappe.db.exists("User", email):
				frappe.get_doc(
					{
						"doctype": "User",
						"email": email,
						"first_name": role,
						"send_welcome_email": 0,
						"roles": [{"role": role}],
					}
				).insert(ignore_permissions=True)

	def test_role_matrix(self):
		for doctype, expected in ROLE_MATRIX.items():
			for role, rights in zip(ROLES, expected, strict=True):
				with self.subTest(doctype=doctype, role=role):
					self.assertEqual(_role_rights(doctype, role), rights)

	def test_every_whitelisted_preview_refuses_a_user_without_the_right(self):
		doctypes = _previewed_doctypes()
		self.assertLessEqual(PREVIEWED_DOCTYPES, doctypes)
		# Called directly, as /api/v2's own write check would hide a missing Books check.
		documents = [frappe.new_doc(doctype) for doctype in sorted(doctypes)]
		with self.set_user(ensure_user(NO_ROLE_USER)):
			for doc in documents:
				with self.subTest(doctype=doc.doctype):
					self.assertRaises(frappe.PermissionError, doc.preview)

	def test_books_user_submits_and_cancels_invoice(self):
		invoice = self._make_invoice_as(BOOKS_USER)
		with self.set_user(BOOKS_USER):
			invoice.submit()
			invoice.cancel()
		self.assertEqual(invoice.docstatus, 2)

	def test_with_pos_on_only_managers_go_past_its_discount_limit_on_any_invoice(self):
		_set_pos_discount_limit(pos_enabled=1)
		self.assertRaisesRegex(
			frappe.ValidationError,
			"does not allow editing the discount",
			self._make_invoice_as,
			BOOKS_USER,
			discount=10,
		)
		self.assertEqual(self._make_invoice_as(MANAGER, discount=10).items[0].discount_percentage, 10)

	def test_with_pos_off_books_users_discount_any_invoice(self):
		_set_pos_discount_limit(pos_enabled=0)
		self.assertEqual(self._make_invoice_as(BOOKS_USER, discount=10).items[0].discount_percentage, 10)

	def test_only_managers_open_financial_reports(self):
		for report in FINANCIAL_REPORTS:
			with self.subTest(report=report):
				with self.set_user(BOOKS_USER):
					self.assertRaises(frappe.PermissionError, get_report_doc, report)
				for user in (MANAGER, SYSTEM_MANAGER):
					with self.set_user(user):
						get_report_doc(report)

	def test_books_user_opens_stock_reports(self):
		with self.set_user(BOOKS_USER):
			for report in STOCK_REPORTS:
				get_report_doc(report)

	def test_books_user_gets_invoice_totals_but_no_ledger_totals(self):
		with self.set_user(BOOKS_USER):
			get_invoice_summary("Books Sales Invoice", "This Month")
			for method in (get_cashflow, get_profit_and_loss, get_top_expenses):
				with self.subTest(method=method.__name__):
					self.assertRaises(frappe.PermissionError, method, "This Month")
			self.assertRaises(frappe.PermissionError, get_account_balances)

	def test_books_user_keeps_the_accounts_the_server_chooses(self):
		income = make_account("Rights Income", root_type="Income", account_type="Income Account")
		other_income = make_account("Rights Other Income", root_type="Income", account_type="Income Account")
		expense = make_account("Rights Expense", root_type="Expense", account_type="Expense Account")
		receivable = make_account("Rights Receivable", account_type="Receivable")
		other_receivable = make_account("Rights Other Receivable", account_type="Receivable")
		item = make_item(income.name, expense.name)
		party = make_customer(receivable.name)
		row = {"item_code": item.name, "income_account": other_income.name, "price_list_rate": 100, "qty": 1}

		with self.set_user(BOOKS_USER):
			edited = frappe.get_doc("Books Item", item.name)
			edited.item_defaults[0].income_account = other_income.name
			edited.save()
			invoice = make_invoice(
				"Books Sales Invoice", party.name, other_receivable.name, item.name, income.name, items=[row]
			)

			read_back = read_doc("Books Sales Invoice", invoice.name)

		item.reload()
		self.assertEqual(item.item_defaults[0].income_account, income.name)
		self.assertEqual(invoice.debit_to, receivable.name)
		self.assertEqual(invoice.items[0].income_account, income.name)
		self.assertIsNone(read_back["debit_to"])
		self.assertIsNone(read_back["items"][0]["income_account"])

	def test_books_user_sets_an_items_default_warehouse_but_not_its_accounts(self):
		income = make_account("Warehouse Income", root_type="Income", account_type="Income Account")
		other_income = make_account(
			"Warehouse Other Income", root_type="Income", account_type="Income Account"
		)
		expense = make_account("Warehouse Expense", root_type="Expense", account_type="Expense Account")
		warehouse = make_warehouse("Rights Warehouse").name
		item = make_item(income.name, expense.name)
		# A new item's accounts come from the defaults the server fills.
		make_item_default_sources()

		with self.set_user(BOOKS_USER):
			edited = frappe.get_doc("Books Item", item.name)
			edited.item_defaults[0].default_warehouse = warehouse
			edited.item_defaults[0].income_account = other_income.name
			edited.save()
			new = frappe.get_doc(
				{
					"doctype": "Books Item",
					"item_code": unique_name("Rights Item"),
					"stock_uom": "Unit",
					"item_defaults": [{"default_warehouse": warehouse, "income_account": other_income.name}],
				}
			).insert()

		item.reload()
		self.assertEqual(
			[item.item_defaults[0].default_warehouse, item.item_defaults[0].income_account],
			[warehouse, income.name],
		)
		self.assertEqual(new.item_defaults[0].default_warehouse, warehouse)
		self.assertEqual(new.item_defaults[0].income_account, "Sales")

	def test_books_user_cannot_write_config(self):
		account = make_account("Permission Tax", account_type="Tax")
		with self.set_user(BOOKS_USER):
			self.assertRaises(frappe.PermissionError, make_tax, account.name)

	def test_only_system_manager_writes_print_formats_books_roles_print(self):
		values = {
			"doctype": "Print Format",
			"name": unique_name("Manager Format"),
			"doc_type": "Books Sales Invoice",
			"custom_format": 1,
			"html": "<div>{{ doc.name }}</div>",
		}
		with self.set_user(MANAGER):
			self.assertRaises(frappe.PermissionError, frappe.get_doc(values).insert)
		with self.set_user(SYSTEM_MANAGER):
			print_format = frappe.get_doc(values).insert()
		with self.set_user(BOOKS_USER):
			self.assertTrue(frappe.has_permission("Print Format", "print"))
			print_format.html = "<p>{{ doc.name }}</p>"
			self.assertRaises(frappe.PermissionError, print_format.save)

	def test_only_managers_import(self):
		importable = frappe.get_all(
			"DocType", filters={"module": "Frappe Books", "allow_import": 1}, pluck="name"
		)
		for doctype in importable:
			with self.subTest(doctype=doctype):
				importers = {perm.role for perm in frappe.get_meta(doctype).permissions if perm.get("import")}
				self.assertEqual(importers, {"Books Manager", "System Manager"})

		for user, doctype, allowed in (
			(BOOKS_USER, "Books Sales Invoice", False),
			(MANAGER, "Books Sales Invoice", True),
			(SYSTEM_MANAGER, "Books Sales Invoice", True),
			(MANAGER, "Books GL Entry", False),
		):
			with self.subTest(user=user, doctype=doctype), self.set_user(user):
				self.assertEqual(frappe.has_permission(doctype, "import"), allowed)

	def test_only_books_manager_starts_data_imports(self):
		with self.set_user(MANAGER):
			own = _new_data_import().insert()
			self.assertTrue(own.has_permission("write"))
		with self.set_user(BOOKS_USER):
			self.assertRaises(frappe.PermissionError, _new_data_import().insert)

	def test_books_manager_reads_only_its_own_data_imports(self):
		other = _new_data_import().insert()
		with self.set_user(MANAGER):
			self.assertFalse(frappe.has_permission("Data Import", "read", other))

	def test_ledger_writes_follow_docperms(self):
		with self.set_user(MANAGER):
			for doctype in ("Books GL Entry", "Books Stock Ledger Entry", "Books Loyalty Point Entry"):
				with self.subTest(doctype=doctype):
					self.assertRaises(frappe.PermissionError, client.insert, {"doctype": doctype})

	def test_documents_hide_fields_above_the_users_permlevel(self):
		party = make_customer(make_account("Permlevel Receivable", account_type="Receivable").name)
		party.db_set("email_id", "hidden@example.com")
		email = frappe.get_meta("Books Customer").get_field("email_id")
		with patch.object(email, "permlevel", 2), self.set_user(BOOKS_USER):
			# Frappe gives a removed Read Only field as "".
			self.assertFalse(read_doc("Books Customer", party.name).get("email_id"))

	def test_counts_skip_documents_the_user_cannot_read(self):
		readable, hidden = _seed_delivery_note(), _seed_delivery_note()
		add_user_permission("Books Delivery Note", readable, BOOKS_USER)
		filters = [["name", "in", [readable, hidden]]]
		with self.set_user(BOOKS_USER), patch.dict(frappe.form_dict, {"filters": filters}):
			self.assertEqual(count("Books Delivery Note"), 1)

	def test_search_skips_documents_the_user_cannot_read(self):
		readable, hidden = _seed_delivery_note(), _seed_delivery_note()
		add_user_permission("Books Delivery Note", readable, BOOKS_USER)
		build_search_index()
		BooksSearch().index_documents_by_name("Books Delivery Note", [readable, hidden])
		with self.set_user(BOOKS_USER):
			self.assertEqual(_search_delivery_notes(hidden), [])
			self.assertEqual(_search_delivery_notes(readable), [readable])

	def test_link_search_skips_documents_the_user_cannot_read(self):
		readable, hidden = _seed_delivery_note(), _seed_delivery_note()
		add_user_permission("Books Delivery Note", readable, BOOKS_USER)
		with self.set_user(BOOKS_USER):
			found = [row["value"] for row in search_link("Books Delivery Note", "", page_length=50)]
		self.assertIn(readable, found)
		self.assertNotIn(hidden, found)

	def test_linked_entries_need_the_document_and_hide_unreadable_links(self):
		original = _seed_delivery_note()
		readable_return = _seed_delivery_note(return_against=original)
		_seed_delivery_note(return_against=original)
		for name in (original, readable_return):
			add_user_permission("Books Delivery Note", name, BOOKS_USER)
		hidden = _seed_delivery_note()
		with self.set_user(BOOKS_USER):
			self.assertEqual(
				get_linked_entries("Books Delivery Note", original),
				{"Books Delivery Note": [readable_return]},
			)
			self.assertRaises(frappe.PermissionError, get_linked_entries, "Books Delivery Note", hidden)

	def _make_invoice_as(self, user, discount=0):
		receivable = make_account("Permission Receivable", account_type="Receivable")
		income = make_account("Permission Income", root_type="Income", account_type="Income Account")
		expense = make_account("Permission Expense", root_type="Expense", account_type="Expense Account")
		party = make_customer(receivable.name)
		item = make_item(income.name, expense.name)
		set_company_value("default_discount_account", expense.name)
		row = {
			"item_code": item.name,
			"income_account": income.name,
			"price_list_rate": 100,
			"qty": 2,
			"discount_percentage": discount,
		}
		with self.set_user(user):
			return make_invoice(
				"Books Sales Invoice", party.name, receivable.name, item.name, income.name, items=[row]
			)


def _set_pos_discount_limit(pos_enabled):
	frappe.db.set_single_value("Books Accounting Settings", "enable_discounts_and_margin", 1)
	frappe.db.set_single_value("Books Inventory Settings", "enable_point_of_sale", pos_enabled)
	frappe.db.set_single_value("Books POS Settings", {"pos_profile": None, "allow_discount_change": 0})


def _previewed_doctypes():
	"""The Books DocTypes whose controller whitelists a preview."""
	doctypes = frappe.get_all(
		"DocType", filters={"module": ["in", get_module_list("frappe_books")], "istable": 0}, pluck="name"
	)
	return {
		doctype
		for doctype in doctypes
		if getattr(get_controller(doctype), "preview", None) in frappe.whitelisted
	}


def _role_rights(doctype, role):
	rows = [row for row in frappe.get_meta(doctype).permissions if row.role == role and not row.permlevel]
	return {right for right in RIGHTS for row in rows if row.get(right)}


def _new_data_import():
	return frappe.get_doc(
		{"doctype": "Data Import", "reference_doctype": "Books Customer", "import_type": "Insert New Records"}
	)


def _search_delivery_notes(name):
	return [row["name"] for row in search(name, ["Books Delivery Note"])]


def _seed_delivery_note(return_against=None):
	doc = frappe.get_doc(
		{
			"doctype": "Books Delivery Note",
			"name": frappe.generate_hash(),
			"docstatus": 1,
			"return_against": return_against,
			"items": [{"item_code": "Keyboard", "qty": 1}],
		}
	)
	doc.db_insert()
	doc.items[0].db_insert()
	return doc.name
