import frappe
from frappe.tests import IntegrationTestCase

from frappe_books.coa import STANDARD_CHART, chart_options, ensure_chart, load_chart
from frappe_books.company import company_value, default_company
from frappe_books.frappe_books.doctype.books_accounting_settings import books_accounting_settings
from frappe_books.frappe_books.doctype.books_accounting_settings.books_accounting_settings import (
	POINT_OF_SALE_FEATURES,
)
from frappe_books.frappe_books.doctype.books_inventory_settings import books_inventory_settings
from frappe_books.frappe_books.doctype.books_system_settings.books_system_settings import (
	set_display_precision,
)
from frappe_books.series import default_series
from frappe_books.tests.accounting import make_account, make_number_series, set_company_value, unique_name

COMPANY = {
	"fullname": "Settings Owner",
	"bank_name": "Settings Test Bank",
	"year_start_date": "2026-04-01",
	"year_end_date": "2027-03-31",
}


class IntegrationTestSettingsRules(IntegrationTestCase):
	def test_every_chart_links_each_account_to_a_parent_it_contains(self):
		for chart in chart_options():
			with self.subTest(chart=chart["name"]):
				accounts = load_chart(chart["name"])
				names = {account.name for account in accounts}
				self.assertTrue(all(account.name == account.name.strip() for account in accounts))
				self.assertTrue(all(account.parent in names for account in accounts if account.parent))

	def test_enabling_discounting_creates_the_discount_account(self):
		ensure_chart(load_chart(STANDARD_CHART))
		frappe.db.delete("Books Account", {"name": "Discounts"})
		set_company_value("default_discount_account", None)
		settings = _accounting_settings(enable_discounts_and_margin=0)

		settings.enable_discounts_and_margin = 1
		settings.save()

		self.assertEqual(company_value("default_discount_account"), "Discounts")
		account = frappe.get_doc("Books Account", "Discounts")
		self.assertEqual(
			(account.parent_account, account.root_type, account.account_type, account.is_group),
			("Indirect Income", "Income", "Income Account", 0),
		)

	def test_point_of_sale_without_inventory_turns_on_its_inventory_features(self):
		frappe.db.set_single_value("Books Inventory Settings", dict.fromkeys(POINT_OF_SALE_FEATURES, 0))
		settings = _accounting_settings(enable_point_of_sale_with_out_inventory=0)

		settings.enable_point_of_sale_with_out_inventory = 1
		settings.save()

		inventory_settings = frappe.get_single("Books Inventory Settings")
		for fieldname in POINT_OF_SALE_FEATURES:
			self.assertTrue(inventory_settings.get(fieldname), fieldname)

	def test_a_pos_can_list_all_items(self):
		settings = frappe.get_single("Books POS Settings")
		cash = make_account("POS Cash", account_type="Cash").name
		settings.update({"item_visibility": "All Items", "cash_account": cash})
		settings.save()
		profile = frappe.get_doc(
			{
				"doctype": "Books POS Profile",
				"name": unique_name("POS Profile"),
				"warehouse": "Stores",
				"item_visibility": "All Items",
			}
		).insert()

		self.assertEqual((settings.item_visibility, profile.item_visibility), ("All Items", "All Items"))

	def test_one_way_switches_cannot_be_turned_off(self):
		_accounting_settings()
		switches = {
			"Books Accounting Settings": books_accounting_settings.ONE_WAY_SWITCHES,
			"Books Inventory Settings": books_inventory_settings.ONE_WAY_SWITCHES,
		}
		for doctype, fieldnames in switches.items():
			for fieldname in fieldnames:
				with self.subTest(fieldname=fieldname):
					frappe.db.set_single_value(doctype, fieldname, 1)
					settings = frappe.get_single(doctype)
					settings.set(fieldname, 0)
					self.assertRaisesRegex(frappe.ValidationError, "cannot be disabled", settings.save)

	def test_coupon_code_turns_off_with_pricing_rule(self):
		settings = _accounting_settings(
			enable_discounts_and_margin=1, enable_pricing_rule=1, enable_coupon_code=1
		)
		settings.enable_pricing_rule = 0
		settings.save()

		self.assertFalse(frappe.db.get_single_value("Books Accounting Settings", "enable_coupon_code"))

	def test_only_the_setup_changes_setup_complete(self):
		for before in (1, 0):
			with self.subTest(before=before):
				settings = _accounting_settings(setup_complete=before)
				settings.setup_complete = int(not before)
				self.assertRaisesRegex(frappe.ValidationError, "Only the setup wizard", settings.save)

	def test_the_fiscal_year_ends_after_it_starts_within_a_year(self):
		for end, error in (("2026-03-31", "must be after"), ("2027-04-01", "longer than one year")):
			with self.subTest(end=end):
				settings = _accounting_settings()
				settings.year_end_date = end
				self.assertRaisesRegex(frappe.ValidationError, error, settings.save)

		settings = _accounting_settings()
		settings.year_end_date = "2026-12-31"
		settings.save()

	def test_email_and_phone_values_must_be_valid(self):
		invalid_values = [
			(
				"Books Customer",
				{"customer_name": unique_name("Format Test"), "email_id": "not-an-email"},
				frappe.InvalidEmailAddressError,
			),
			(
				"Books Customer",
				{"customer_name": unique_name("Format Test"), "mobile_no": "call me"},
				frappe.InvalidPhoneNumberError,
			),
			(
				"Books Lead",
				{"lead_name": unique_name("Format Test"), "email_id": "not-an-email"},
				frappe.InvalidEmailAddressError,
			),
			(
				"Books Lead",
				{"lead_name": unique_name("Format Test"), "mobile_no": "call me"},
				frappe.InvalidPhoneNumberError,
			),
		]
		for doctype, values, error in invalid_values:
			with self.subTest(doctype=doctype, values=values):
				doc = frappe.get_doc({"doctype": doctype, "name": unique_name("Format Test"), **values})
				self.assertRaises(error, doc.insert)
		company = frappe.get_doc("Books Company", default_company())
		company.email = "not-an-email"
		self.assertRaises(frappe.InvalidEmailAddressError, company.save)

	def test_display_precision_stays_between_zero_and_nine(self):
		for precision in (-1, 10):
			with self.subTest(precision=precision):
				self.assertRaisesRegex(
					frappe.ValidationError,
					"should have a value between 0 and 9",
					set_display_precision,
					precision,
				)

	def test_default_number_series_come_from_books_defaults_else_the_standard_prefix(self):
		series = make_number_series("SalesInvoice")
		frappe.db.set_single_value(
			"Books Defaults", {"sales_invoice_number_series": series, "payment_number_series": None}
		)

		self.assertEqual(
			[
				default_series(doctype)
				for doctype in ("Books Sales Invoice", "Books Payment Entry", "Books Pricing Rule")
			],
			[series, "PAY-", "PRLE-"],
		)

	def test_a_default_number_series_must_number_its_document_type(self):
		defaults = frappe.get_single("Books Defaults")
		defaults.sales_invoice_number_series = make_number_series("PurchaseInvoice")
		self.assertRaisesRegex(frappe.ValidationError, "is not for Books Sales Invoice", defaults.save)

		# A refused save has stamped the document, so a later save starts from the stored one.
		defaults = frappe.get_single("Books Defaults")
		defaults.sales_invoice_number_series = make_number_series("SalesInvoice")
		defaults.save()

	def test_settings_refuse_values_books_cannot_use(self):
		weighted = _weighted_barcode_values()
		for doctype, values, error in (
			("Books System Settings", {"date_format": "qq/zz"}, "not a date format"),
			("Books System Settings", {"internal_precision": 50}, "cannot be more than"),
			("Books Print Settings", {"email": "bad"}, "not a valid Email"),
			("Books Print Settings", {"phone": "abc!!"}, "not a valid Phone"),
			("Books Print Settings", {"color": "notacolor"}, "must be a colour"),
			("Books POS Settings", {**weighted, "check_digits": -5}, "cannot be negative"),
			("Books POS Settings", {**weighted, "item_code_digits": 0}, "needs"),
			("Books POS Settings", {**weighted, "item_weight_digits": 100}, "at most"),
		):
			with self.subTest(doctype=doctype, values=values):
				settings = frappe.get_single(doctype)
				settings.update(values)
				self.assertRaisesRegex(frappe.ValidationError, error, settings.save)

	def test_a_weighted_barcode_takes_a_prefix_code_and_weight(self):
		settings = frappe.get_single("Books POS Settings")
		settings.update(_weighted_barcode_values())
		settings.save()


def _weighted_barcode_values():
	"""POS settings a weighted barcode can be saved with."""
	return {
		"cash_account": make_account("POS Cash", account_type="Cash").name,
		"weight_enabled_barcode": 1,
		"check_digits": 21,
		"item_code_digits": 5,
		"item_weight_digits": 5,
	}


def _accounting_settings(**values):
	frappe.db.set_single_value("Books Accounting Settings", {**COMPANY, **values})
	return frappe.get_single("Books Accounting Settings")
