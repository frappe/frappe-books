import frappe
from frappe.api.v2 import run_doc_method
from frappe.permissions import add_permission, update_permission_property
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate, set_request

from frappe_books.accounting.money import company_currency
from frappe_books.returns import map_return
from frappe_books.tests.accounting import (
	ensure_user,
	foreign_currency,
	ledger_entries,
	make_account,
	make_customer,
	make_invoice,
	make_item,
	make_price_list,
	make_supplier,
	make_tax,
	set_company_value,
	unique_name,
)

COMPARED_FIELDS = (
	"net_total",
	"total_taxes_and_charges",
	"grand_total",
	"base_grand_total",
	"outstanding_amount",
)
COMPARED_ROW_FIELDS = (
	"item_code",
	"price_list_rate",
	"rate",
	"amount",
	"item_tax_template",
	"income_account",
	"discount_percentage",
	"discount_amount",
	"pricing_rules",
	"is_free_item",
)
TAX_FIELDS = ("charge_type", "account_head", "rate", "tax_amount", "total")
CREATOR = "books-preview-creator@example.com"


class IntegrationTestInvoicePreview(IntegrationTestCase):
	def setUp(self):
		set_request(method="POST", path="/api/v2/method/run_doc_method")
		self.receivable = make_account("Preview Receivable", account_type="Receivable")
		self.income = make_account("Preview Sales", root_type="Income", account_type="Income Account")
		self.expense = make_account("Preview Expense", root_type="Expense", account_type="Expense Account")
		tax_account = make_account("Preview Tax", root_type="Liability", account_type="Tax")
		set_company_value("default_discount_account", self.expense.name)
		frappe.db.set_single_value(
			"Books Accounting Settings", {"enable_pricing_rule": 1, "enable_price_list": 1}
		)
		self.party = make_customer(self.receivable.name)
		self.item = make_item(
			self.income.name, self.expense.name, make_tax(tax_account.name).name, standard_rate=100
		)
		self.values = self._invoice_values()

	def test_preview_matches_the_saved_calculation(self):
		preview = _preview(self.values)
		saved = _insert(self.values)

		for field in COMPARED_FIELDS:
			self.assertEqual(preview[field], saved[field], field)
		self.assertEqual(_rows(preview["taxes"], TAX_FIELDS), _rows(saved["taxes"], TAX_FIELDS))
		self.assertEqual(
			_rows(preview["items"], COMPARED_ROW_FIELDS), _rows(saved["items"], COMPARED_ROW_FIELDS)
		)
		# The price list's 80, less the coupon's 25%.
		self.assertEqual((preview["items"][0]["price_list_rate"], preview["items"][0]["rate"]), (80, 60))
		self.assertTrue(preview["items"][-1]["is_free_item"])

	def test_preview_keeps_client_row_names(self):
		preview = _preview(self.values)

		self.assertEqual([row["name"] for row in preview["items"]][:2], ["client-row-1", "client-row-2"])
		self.assertIsNone(preview["name"])

	def test_preview_writes_nothing(self):
		writes = frappe.db.transaction_writes
		invoices = frappe.db.count("Books Sales Invoice")

		_preview(self.values)

		self.assertEqual(frappe.db.transaction_writes, writes)
		self.assertEqual(frappe.db.count("Books Sales Invoice"), invoices)

	def test_preview_recalculates_an_edited_draft_without_saving_it(self):
		saved = _insert(self.values)
		# /books leaves the quantity that follows an edited one for the server to fill.
		row = {key: value for key, value in saved["items"][0].items() if key != "qty"}
		edited = {**saved, "items": [{**row, "stock_qty": 4}]}

		preview = _preview(edited)

		# Four at 80 less the coupon's 25%.
		self.assertEqual(preview["net_total"], 240)
		self.assertEqual(
			frappe.db.get_value("Books Sales Invoice", saved["name"], "net_total"), saved["net_total"]
		)

	def test_preview_needs_create_for_a_new_invoice_and_write_for_a_saved_one(self):
		saved = _insert(self.values)
		role = frappe.get_doc({"doctype": "Role", "role_name": unique_name("Books Invoice Creator")}).insert()
		add_permission("Books Sales Invoice", role.name)
		update_permission_property("Books Sales Invoice", role.name, 0, "create", 1)

		with self.set_user(ensure_user(CREATOR, role.name)):
			# Frappe's /api/v2 run_doc_method also needs write; the controller's rule needs create.
			invoice = frappe.get_doc(_new_document(self.values))
			invoice.preview()
			self.assertEqual(invoice.net_total, saved["net_total"])
			self.assertRaises(frappe.PermissionError, _preview, saved)

	def test_a_preview_of_a_draft_changed_since_it_was_read_is_refused(self):
		saved = _insert(self.values)
		frappe.db.set_value("Books Sales Invoice", saved["name"], "terms", "Changed elsewhere")

		self.assertRaises(frappe.TimestampMismatchError, _preview, saved)

	def test_preview_starts_a_new_invoice_with_its_defaults(self):
		frappe.db.set_single_value(
			"Books Defaults",
			{"sales_invoice_terms": "Pay in 30 days", "sales_payment_account": self.expense.name},
		)
		invoice = frappe.new_doc("Books Sales Invoice", party=self.party.name)
		invoice.make_auto_payment = None

		invoice.preview()

		self.assertEqual(
			invoice.naming_series,
			frappe.db.get_single_value("Books Defaults", "sales_invoice_number_series") or "SINV-",
		)
		self.assertEqual((invoice.terms, invoice.make_auto_payment), ("Pay in 30 days", 1))

	def test_a_row_tax_left_out_follows_the_item_and_a_cleared_one_stays_cleared(self):
		row = {"item_code": self.item.name, "qty": 1}
		values = {"customer": self.party.name, "posting_date": nowdate(), "items": [row]}
		template = self.item.taxes[0].item_tax_template
		self.assertEqual(_preview(values)["items"][0]["item_tax_template"], template)

		cleared = {**values, "items": [{**row, "item_tax_template": ""}]}
		saved = _insert(cleared)
		self.assertFalse(_preview(cleared)["items"][0].get("item_tax_template"))
		self.assertFalse(saved["items"][0].get("item_tax_template"))
		self.assertEqual((saved["grand_total"], saved["taxes"]), (100, []))
		resaved = frappe.get_doc("Books Sales Invoice", saved["name"]).save()
		self.assertFalse(resaved.items[0].item_tax_template)

	def test_an_edit_that_rates_follow_prices_rows_again_except_manual_ones(self):
		price_list = make_price_list((self.item.name, "Unit", 80))
		rows = [
			{"item_code": self.item.name, "qty": 1, "price_list_rate": 100},
			{"item_code": self.item.name, "qty": 1, "price_list_rate": 90, "is_manual_rate": 1},
		]
		values = {**self._draft(rows), "selling_price_list": price_list.name}

		# The client sends the rates it shows; only an edit they follow prices them again.
		self.assertEqual(_rates(_preview(values)), [100, 90])
		for field in ("selling_price_list", "posting_date", "conversion_rate", "customer"):
			self.assertEqual(_rates(_preview(values, changed=[field])), [80, 90], field)

	def test_a_rate_typed_with_an_edit_that_rates_follow_stays(self):
		values = self._draft(
			[{"name": "row-1", "item_code": self.item.name, "qty": 1, "price_list_rate": 90}]
		)

		for field in ("posting_date", "conversion_rate", "customer"):
			preview = _preview(values, changed=[field, "items.row-1.price_list_rate"])
			self.assertEqual(_row(preview, "price_list_rate", "is_manual_rate"), (90, 1), field)

	def test_a_new_party_fills_its_account_currency_and_rate_again(self):
		other = make_account("Preview Other Receivable", account_type="Receivable")
		values = {
			**self._draft(),
			"debit_to": other.name,
			"currency": foreign_currency(),
			"conversion_rate": 80,
		}

		self.assertEqual(_preview(values)["debit_to"], other.name)
		preview = _preview(values, changed=["customer"])
		self.assertEqual(
			(preview["debit_to"], preview["currency"], preview["conversion_rate"]),
			(self.receivable.name, company_currency(), 1),
		)
		# An account the user picked after the party stays.
		self.assertEqual(_preview(values, changed=["customer", "debit_to"])["debit_to"], other.name)

	def test_a_new_template_replaces_the_tax_rows(self):
		freight = make_account("Preview Freight", root_type="Liability", account_type="Tax").name
		template = frappe.get_doc(
			{
				"doctype": "Books Sales Taxes and Charges Template",
				"title": unique_name("Preview Taxes"),
				"taxes": [{"charge_type": "Actual", "account_head": freight, "tax_amount": 25}],
			}
		).insert()
		stale = {"charge_type": "Actual", "account_head": freight, "tax_amount": 5}
		values = {**self._draft(), "taxes_and_charges": template.name, "taxes": [stale]}

		self.assertEqual(_tax_amounts(_preview(values)), [5])
		self.assertEqual(_tax_amounts(_preview(values, changed=["taxes_and_charges"])), [25])

	def test_a_return_keeps_its_rates_when_its_date_changes(self):
		original = make_invoice(
			"Books Sales Invoice", self.party.name, self.receivable.name, self.item.name, self.income.name
		).submit()
		values = {
			**self._draft([{"item_code": self.item.name, "qty": -1, "price_list_rate": 95}]),
			"return_against": original.name,
		}

		self.assertEqual(_rates(_preview(values, changed=["posting_date"])), [95])

	def test_a_return_keeps_its_original_currency_and_exchange_rate(self):
		currency = foreign_currency()
		party = make_customer(self.receivable.name, default_currency=currency)
		original = make_invoice(
			"Books Sales Invoice",
			party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			conversion_rate=1.25,
		).submit()
		frappe.db.set_value(party.doctype, party.name, "default_currency", company_currency())
		values = {
			**self._draft([{"item_code": self.item.name, "qty": -1, "price_list_rate": 90}]),
			"customer": party.name,
			"return_against": original.name,
		}

		for changed in ([], ["posting_date"]):
			preview = _preview(values, changed=changed)
			self.assertEqual((preview["currency"], preview["conversion_rate"]), (currency, 1.25), changed)
		missing = _preview({**values, "return_against": "SINV-MISSING"})
		self.assertEqual(missing["currency"], company_currency())

		credit_note = map_return(original.doctype, original.name)
		credit_note.items[0].qty = -1
		credit_note.insert().submit()
		self.assertEqual((credit_note.currency, credit_note.conversion_rate), (currency, 1.25))
		# 99 in the original's currency, 90 with its tax, credited at its rate.
		entries = ledger_entries(credit_note.doctype, credit_note.name)
		self.assertIn(
			(self.receivable.name, 0, 123.75), [(row.account, row.debit, row.credit) for row in entries]
		)

	def test_a_return_preview_needs_read_access_to_its_original(self):
		original = make_invoice(
			"Books Sales Invoice", self.party.name, self.receivable.name, self.item.name, self.income.name
		).submit()
		role = frappe.get_doc({"doctype": "Role", "role_name": unique_name("Books Return Creator")}).insert()
		add_permission("Books Sales Invoice", role.name)
		update_permission_property("Books Sales Invoice", role.name, 0, "read", 0)
		update_permission_property("Books Sales Invoice", role.name, 0, "create", 1)
		values = {**self._draft([{"item_code": self.item.name, "qty": -1}]), "return_against": original.name}

		with self.set_user(ensure_user(CREATOR, role.name)):
			invoice = frappe.get_doc(_new_document(values))
			self.assertRaises(frappe.PermissionError, invoice.preview)

	def test_a_row_edit_fills_what_follows_it(self):
		other = make_item(self.income.name, self.expense.name, standard_rate=40)
		row = {"name": "row-1", "item_code": other.name, "qty": 3, "stock_qty": 6, "price_list_rate": 100}
		values = self._draft([row])

		# Without edits, the sent rate stays and the quantity gives the stock quantity.
		self.assertEqual(_row(_preview(values), "price_list_rate", "qty"), (100, 3))
		# A new item takes its own rate; a typed stock quantity gives the quantity.
		edited = _preview(values, changed=["items.row-1.item_code", "items.row-1.stock_qty"])
		self.assertEqual(_row(edited, "price_list_rate", "qty", "is_manual_rate"), (40, 6, 0))
		typed = _preview(values, changed=["items.row-1.price_list_rate"])
		self.assertEqual(_row(typed, "price_list_rate", "is_manual_rate"), (100, 1))

	def test_a_new_item_on_a_purchase_row_clears_its_batch(self):
		payable = make_account("Preview Payable", root_type="Liability", account_type="Payable")
		row = {"name": "row-1", "item_code": self.item.name, "qty": 1, "batch_no": "OLD-BATCH"}
		values = {"supplier": make_supplier(payable.name).name, "posting_date": nowdate(), "items": [row]}

		for changed, batch in (([], "OLD-BATCH"), (["items.row-1.item_code"], None)):
			invoice = frappe.get_doc({"doctype": "Books Purchase Invoice", **values, "__islocal": 1})
			invoice.preview(changed=changed)
			self.assertEqual(invoice.items[0].batch_no, batch)

	def test_a_row_keeps_a_discount_percentage_or_an_amount(self):
		frappe.db.set_single_value("Books Accounting Settings", "enable_discounts_and_margin", 1)
		row = {"name": "row-1", "item_code": self.item.name, "qty": 1, "price_list_rate": 100}
		values = self._draft([{**row, "discount_percentage": 10, "discount_amount": 5}])

		amount = _preview(values, changed=["items.row-1.discount_amount"])
		self.assertEqual(_row(amount, "discount_percentage", "discount_amount", "rate"), (0, 5, 95))
		percentage = _preview(values, changed=["items.row-1.discount_percentage"])
		self.assertEqual(_row(percentage, "discount_percentage", "discount_amount", "rate"), (10, 10, 90))

	def test_a_preview_fills_a_row_whose_discount_its_save_refuses(self):
		frappe.db.set_single_value("Books Accounting Settings", "enable_discounts_and_margin", 1)
		row = {"item_code": self.item.name, "qty": 1, "price_list_rate": 100, "discount_amount": 101}

		self.assertEqual(_row(_preview({**self._draft([row]), "is_pos": 1}), "discount_amount"), (101,))

	def test_the_pos_cart_is_told_of_a_rate_or_discount_its_save_refuses(self):
		frappe.db.set_single_value("Books Accounting Settings", "enable_discounts_and_margin", 1)
		row = {"item_code": self.item.name, "qty": 1, "price_list_rate": 100}
		for edit, message in (
			({"price_list_rate": -1}, "rate cannot be negative"),
			({"discount_percentage": 101}, "between 0 and 100"),
			({"discount_amount": 101}, "cannot exceed the row rate"),
		):
			with self.subTest(edit=edit), self.assertRaisesRegex(frappe.ValidationError, message):
				_check_prices(self._draft([{**row, **edit}]))
		with self.assertRaisesRegex(frappe.ValidationError, "cannot exceed the row amount with taxes"):
			_check_prices({**self._draft([{**row, "discount_amount": 1000}]), "discount_after_tax": 1})

		# A full percentage's amount, rounded to the currency, is above a sub-cent rate.
		_check_prices(self._draft([{**row, "price_list_rate": 1.219512195, "discount_percentage": 100}]))
		# Another row's discount does not block the edit.
		_check_prices(self._draft([row, {**row, "discount_amount": 101}]))
		# A percentage taken off leaves no amount, though its rounded amount was above the rate.
		removed = {**row, "price_list_rate": 1.219512195, "discount_percentage": 0, "discount_amount": 1.22}
		_check_prices(self._draft([removed]), changed=["items.row-0.discount_percentage"])

	def test_a_tax_row_edit_works_its_amount_out_again(self):
		tax = make_account("Preview Row Tax", root_type="Liability", account_type="Tax").name
		row = {
			"name": "tax-1",
			"charge_type": "On Net Total",
			"account_head": tax,
			"rate": 10,
			"tax_amount": 3,
		}
		values = {**self._draft(), "taxes_and_charges": "", "taxes": [row]}

		preview = _preview(values, changed=["taxes.tax-1.rate"])
		self.assertEqual(_tax_amounts(preview), [10])

	def test_preview_shows_the_totals_before_and_after_the_row_discounts(self):
		frappe.db.set_single_value("Books Accounting Settings", "enable_discounts_and_margin", 1)
		row = {"item_code": self.item.name, "qty": 2, "price_list_rate": 100, "discount_percentage": 10}

		preview = _preview(self._draft([row]))

		# 200 less 10%, and the item template's 10% tax on 180.
		self.assertEqual((preview["gross_total"], preview["total_discount"]), (200, 20))
		self.assertEqual((preview["payable_amount"], preview["grand_total"]), (198, 198))
		self.assertEqual(preview["items"][0]["gross_amount"], 200)

	def test_only_whitelisted_methods_run(self):
		with self.assertRaisesRegex(frappe.PermissionError, "not whitelisted"):
			run_doc_method("calculate", _new_document(self.values))

	def _draft(self, rows=None):
		rows = rows or [{"item_code": self.item.name, "qty": 1}]
		return {"customer": self.party.name, "posting_date": nowdate(), "items": rows}

	def _invoice_values(self):
		free_item = make_item(self.income.name, self.expense.name)
		bundle_item = make_item(self.income.name, self.expense.name, standard_rate=50)
		price_list = make_price_list((self.item.name, "Unit", 80))
		coupon_rule = self._pricing_rule(
			self.item, coupon_code_based=1, rate_or_discount="Discount Percentage", discount_percentage=25
		)
		self._pricing_rule(
			bundle_item,
			price_or_product_discount="Product",
			free_item=free_item.name,
			free_qty=1,
			free_item_uom="Unit",
		)
		coupon = frappe.get_doc(
			{
				"doctype": "Books Coupon Code",
				"coupon_name": frappe.generate_hash(length=8),
				"pricing_rule": coupon_rule.name,
				"valid_from": add_days(nowdate(), -1),
				"valid_upto": add_days(nowdate(), 1),
			}
		).insert()
		return {
			"customer": self.party.name,
			"posting_date": nowdate(),
			"selling_price_list": price_list.name,
			"coupon_code": coupon.name,
			"items": [
				{"name": "client-row-1", "item_code": self.item.name, "qty": 2},
				{"name": "client-row-2", "item_code": bundle_item.name, "qty": 1},
			],
		}

	def _pricing_rule(self, item, **values):
		return frappe.get_doc(
			{
				"doctype": "Books Pricing Rule",
				"title": unique_name("Preview Rule"),
				"items": [{"item_code": item.name, "uom": "Unit"}],
				"price_or_product_discount": "Price",
				"priority": "10",
				**values,
			}
		).insert()


def _preview(document, **kwargs):
	"""Preview the client's copy of an invoice, as /books does through run_doc_method."""
	if "name" not in document:
		document = _new_document(document)
	run_doc_method("preview", document, kwargs)
	return frappe.response.docs.pop().as_dict(convert_dates_to_str=True)


def _check_prices(values, changed=None):
	"""Preview a POS sale checking its first row, as the cart does after an edit of the row's prices."""
	document = _new_document({**values, "is_pos": 1})
	document["items"] = [{"name": f"row-{idx}", **row} for idx, row in enumerate(document["items"])]
	run_doc_method("preview", document, {"check_row": "row-0", "changed": changed})


def _new_document(values):
	return {"doctype": "Books Sales Invoice", **values, "__islocal": 1}


def _insert(values):
	"""Save new values as /books does: new rows go without their client names."""
	rows = [{key: value for key, value in row.items() if key != "name"} for row in values["items"]]
	invoice = frappe.get_doc({"doctype": "Books Sales Invoice", **values, "items": rows}).insert()
	return invoice.as_dict(convert_dates_to_str=True)


def _row(invoice, *fields):
	row = invoice["items"][0]
	return tuple(row.get(field) for field in fields)


def _rates(invoice):
	return [row["price_list_rate"] for row in invoice["items"]]


def _tax_amounts(invoice):
	"""The amounts of the rows not added for the items' tax templates."""
	return [row["tax_amount"] for row in invoice["taxes"] if not row.get("set_by_item_tax_template")]


def _rows(rows, fields):
	return [{field: row.get(field) for field in fields} for row in rows]
