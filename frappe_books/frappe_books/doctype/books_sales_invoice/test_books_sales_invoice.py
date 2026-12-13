# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

from decimal import Decimal
from unittest.mock import patch

import frappe
from frappe.client import insert
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, nowdate

from frappe_books.accounting.invoice import item_discount
from frappe_books.accounting.money import company_currency
from frappe_books.frappe_books.doctype.books_delivery_note.test_books_delivery_note import seed_stock
from frappe_books.frappe_books.doctype.books_pos_opening_entry.test_books_pos_opening_entry import (
	open_shift,
	set_pos_accounts,
)
from frappe_books.returns import map_return
from frappe_books.tests.accounting import (
	company_currency_set,
	enable_features,
	ensure_user,
	foreign_currency,
	ledger_entries,
	make_account,
	make_customer,
	make_invoice,
	make_item,
	make_tax,
	set_company_value,
	set_default_inventory_accounts,
	unique_name,
)


class IntegrationTestBooksSalesInvoice(IntegrationTestCase):
	def setUp(self):
		self.receivable = make_account("Receivable", account_type="Receivable")
		self.income = make_account("Sales", root_type="Income", account_type="Income Account")
		self.expense = make_account("Expense", root_type="Expense", account_type="Expense Account")
		self.tax_account = make_account("Sales Tax", root_type="Liability", account_type="Tax")
		self.discount = make_account("Discount", root_type="Expense", account_type="Expense Account")
		self.party = make_customer(self.receivable.name)
		self.tax = make_tax(self.tax_account.name)
		self.item = make_item(self.income.name, self.expense.name, self.tax.name)
		set_company_value("default_discount_account", self.discount.name)
		# Tests in a class share a transaction, and one of them makes a default template.
		frappe.db.set_value("Books Sales Taxes and Charges Template", {"is_default": 1}, "is_default", 0)

	def test_calculates_and_posts_tax_and_discount(self):
		invoice = self._make_invoice()
		self.assertEqual(Decimal(str(invoice.net_total)), Decimal("180"))
		self.assertEqual(Decimal(str(invoice.taxes[0].tax_amount)), Decimal("18"))
		self.assertEqual(Decimal(str(invoice.grand_total)), Decimal("198"))

		invoice.submit()
		entries = ledger_entries(invoice.doctype, invoice.name)
		self.assertEqual(sum(Decimal(str(row.debit or 0)) for row in entries), Decimal("198"))
		self.assertEqual(sum(Decimal(str(row.credit or 0)) for row in entries), Decimal("198"))
		self.assertEqual(Decimal(str(invoice.db_get("outstanding_amount"))), Decimal("198"))

	def test_item_discount_is_the_rows_discount_before_tax(self):
		invoice = self._make_invoice()
		self.assertEqual((invoice.items[0].rate, invoice.items[0].amount), (90, 180))
		self.assertEqual(item_discount(invoice), Decimal("20"))

	def test_the_api_cannot_set_an_invoice_wide_discount(self):
		values = {
			"doctype": "Books Sales Invoice",
			"customer": self.party.name,
			"posting_date": nowdate(),
			"items": [
				{"item_code": self.item.name, "price_list_rate": 100, "qty": 2, "discount_percentage": 10}
			],
		}
		saved = insert({**values, "set_discount_amount": 1, "discount_amount": 50, "discount_percent": 50})
		invoice = frappe.get_doc(saved.doctype, saved.name).submit()

		self.assertEqual(Decimal(str(invoice.grand_total)), Decimal("198"))
		income = next(
			row for row in ledger_entries(invoice.doctype, invoice.name) if row.account == self.income.name
		)
		self.assertEqual(Decimal(str(income.credit)), Decimal("180"))

	def test_row_tax_defaults_to_the_item_group_tax(self):
		group = frappe.get_doc(
			{
				"doctype": "Books Item Group",
				"item_group_name": unique_name("Taxed Group"),
				"taxes": [{"item_tax_template": self.tax.name}],
			}
		).insert()
		item = make_item(self.income.name, self.expense.name, item_group=group.name)
		invoice = make_invoice(
			"Books Sales Invoice", self.party.name, self.receivable.name, item.name, self.income.name
		)

		self.assertEqual(invoice.items[0].item_tax_template, self.tax.name)
		self.assertEqual(Decimal(str(invoice.taxes[0].tax_amount)), Decimal("18"))

	def test_row_tax_is_the_latest_item_tax_valid_on_the_invoice_date(self):
		later = make_tax(self.tax_account.name, rate=5)
		starts = add_days(nowdate(), 10)
		item = make_item(
			self.income.name,
			self.expense.name,
			taxes=[
				{"item_tax_template": self.tax.name},
				{"item_tax_template": later.name, "valid_from": starts},
			],
		)

		for date, tax in ((nowdate(), self.tax.name), (starts, later.name)):
			with self.subTest(date=date):
				invoice = make_invoice(
					"Books Sales Invoice",
					self.party.name,
					self.receivable.name,
					item.name,
					self.income.name,
					posting_date=date,
				)
				self.assertEqual(invoice.items[0].item_tax_template, tax)

	def test_row_hsn_code_comes_from_the_item_with_its_leading_zero(self):
		item = make_item(self.income.name, self.expense.name, gst_hsn_code="0902")
		invoice = make_invoice(
			"Books Sales Invoice", self.party.name, self.receivable.name, item.name, self.income.name
		)

		self.assertEqual(invoice.items[0].db_get("gst_hsn_code"), "0902")

	def test_row_hsn_code_must_have_4_6_or_8_digits(self):
		invoice = self._make_invoice()
		invoice.items[0].gst_hsn_code = "12A4"

		self.assertRaisesRegex(frappe.ValidationError, "4, 6 or 8 digits", invoice.save)

	def test_item_discount_stays_within_the_row(self):
		for values, message in (
			({"price_list_rate": -1}, "Item rate cannot be negative."),
			({"discount_percentage": 101}, "between 0 and 100"),
			({"discount_percentage": 0, "discount_amount": 101}, "cannot exceed the row rate"),
			({"discount_percentage": 0, "discount_amount": -1}, "cannot exceed the row rate"),
		):
			with self.subTest(values=values):
				invoice = self._make_invoice()
				invoice.items[0].update(values)
				self.assertRaisesRegex(frappe.ValidationError, message, invoice.save)

	def test_quantity_counts_the_rows_unit(self):
		box = frappe.get_doc({"doctype": "Books UOM", "uom_name": unique_name("Box")}).insert()
		self.item.append("uoms", {"uom": box.name, "conversion_factor": 12})
		self.item.save()
		invoice = self._make_invoice()
		invoice.items[0].update(
			{
				"uom": box.name,
				"stock_qty": 24,
				"qty": None,
			}
		)
		invoice.save()

		self.assertEqual(invoice.items[0].qty, 2)

	def test_cancel_posts_reversals_and_clears_outstanding(self):
		invoice = self._make_invoice()
		invoice.submit()
		invoice.cancel()

		entries = ledger_entries(invoice.doctype, invoice.name)
		self.assertEqual(len(entries), 6)
		originals, reversals = entries[:3], entries[3:]
		self.assertCountEqual(
			[(row.account, row.credit, row.debit) for row in originals],
			[(row.account, row.debit, row.credit) for row in reversals],
		)
		self.assertEqual(invoice.db_get("outstanding_amount"), 0)

	def test_multi_currency_posting_balances_with_round_off(self):
		round_off = make_account("Round Off", root_type="Expense", account_type="Round Off")
		set_company_value("round_off_account", round_off.name)
		party = make_customer(self.receivable.name, default_currency=foreign_currency())
		invoice = make_invoice(
			"Books Sales Invoice",
			party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			conversion_rate=1.2345,
		)
		# The total 30.69 is 37.89, but its income 27.90 and tax 2.79 round to 34.44 and 3.44: 0.01 is round off.
		invoice.items[0].update({"price_list_rate": 10, "qty": 3, "discount_percentage": 7})
		invoice.save().submit()

		entries = ledger_entries(invoice.doctype, invoice.name)
		debit = sum(Decimal(str(row.debit or 0)) for row in entries)
		credit = sum(Decimal(str(row.credit or 0)) for row in entries)
		self.assertEqual(debit, credit)
		self.assertEqual(debit, Decimal("37.89"))
		round_off_entry = next(row for row in entries if row.account == round_off.name)
		self.assertEqual(Decimal(str(round_off_entry.credit)), Decimal("0.01"))

	def test_rounds_to_company_currency_precision(self):
		item = make_item(self.income.name, self.expense.name)
		for currency, rate, total in (("KWD", "1.2345", "2.469"), ("JPY", "10.25", "21")):
			with (
				self.subTest(currency=currency),
				company_currency_set(currency),
			):
				invoice = make_invoice(
					"Books Sales Invoice",
					make_customer(self.receivable.name).name,
					self.receivable.name,
					item.name,
					self.income.name,
				)
				invoice.items[0].update(
					{
						"price_list_rate": Decimal(rate),
						"qty": 2,
						"discount_percentage": 0,
						"discount_amount": 0,
					}
				)
				invoice.save().submit()

				self.assertEqual(Decimal(str(invoice.grand_total)), Decimal(total))
				entries = ledger_entries(invoice.doctype, invoice.name)
				self.assertEqual(sum(Decimal(str(row.debit)) for row in entries), Decimal(total))

	def test_rounds_invoice_amounts_to_invoice_currency(self):
		item = make_item(self.income.name, self.expense.name)
		with company_currency_set("JPY"):
			party = make_customer(self.receivable.name, default_currency=foreign_currency())
			invoice = make_invoice(
				"Books Sales Invoice",
				party.name,
				self.receivable.name,
				item.name,
				self.income.name,
				conversion_rate=150,
			)
			invoice.items[0].update(
				{
					"price_list_rate": Decimal("10.25"),
					"qty": 1,
					"discount_percentage": 0,
					"discount_amount": 0,
				}
			)
			invoice.save().submit()

			self.assertEqual(Decimal(str(invoice.grand_total)), Decimal("10.25"))
			self.assertEqual(Decimal(str(invoice.base_grand_total)), Decimal("1538"))
			entries = ledger_entries(invoice.doctype, invoice.name)
			self.assertEqual(sum(Decimal(str(row.debit)) for row in entries), Decimal("1538"))

	def test_partial_returns_share_fixed_discounts(self):
		item = make_item(self.income.name, self.expense.name)
		for row_discount, refund in ((20, 90), (150, 25)):
			with self.subTest(row_discount=row_discount):
				invoice = make_invoice(
					"Books Sales Invoice",
					self.party.name,
					self.receivable.name,
					item.name,
					self.income.name,
				)
				# The discount is per unit: half the row's for each of its two.
				invoice.items[0].update({"discount_amount": row_discount / 2, "discount_percentage": 0})
				invoice.save().submit()

				for _ in range(2):
					credit_note = map_return(invoice.doctype, invoice.name)
					credit_note.items[0].qty = -1
					credit_note.insert().submit()
					self.assertEqual(credit_note.grand_total, -refund)

	def test_return_cannot_credit_more_than_was_billed(self):
		item = make_item(self.income.name, self.expense.name)
		invoice = make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			item.name,
			self.income.name,
		)
		invoice.submit()
		credit_note = frappe.copy_doc(invoice)
		credit_note.update({"docstatus": 0, "return_against": invoice.name})
		credit_note.items[0].qty = -2
		# Each row is credited at its sold rate; an extra charge given back takes the total past the bill.
		credit_note.append(
			"taxes", {"charge_type": "Actual", "account_head": self.discount.name, "tax_amount": -50}
		)

		with self.assertRaisesRegex(frappe.ValidationError, "cannot exceed its value"):
			credit_note.insert()

	def test_return_quantities_are_negative(self):
		invoice = self._make_invoice()
		invoice.submit()
		credit_note = map_return(invoice.doctype, invoice.name)
		credit_note.items[0].qty = 1

		credit_note.insert()

		row = credit_note.items[0]
		self.assertEqual((row.stock_qty, row.qty), (-1, -1))
		self.assertTrue(credit_note.is_return)
		self.assertLess(credit_note.grand_total, 0)

	def test_other_invoices_refuse_negative_quantities(self):
		invoice = self._make_invoice()
		invoice.items[0].qty = -2

		self.assertRaisesRegex(frappe.ValidationError, "Quantity must be greater than zero", invoice.save)

	def test_new_documents_start_with_the_default_terms(self):
		frappe.db.set_single_value("Books Defaults", "sales_invoice_terms", "Pay within 30 days")
		for doctype in ("Books Sales Invoice", "Books Quotation"):
			with self.subTest(doctype=doctype):
				invoice = make_invoice(
					doctype, self.party.name, self.receivable.name, self.item.name, self.income.name
				)
				self.assertEqual(invoice.terms, "Pay within 30 days")

		invoice = self._make_invoice()
		invoice.terms = ""
		invoice.save()
		self.assertEqual(invoice.terms, "")
		without_terms = make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			terms="",
		)
		self.assertEqual(without_terms.terms, "")

	def test_pos_sells_only_in_the_company_currency(self):
		party = make_customer(self.receivable.name, default_currency=foreign_currency())

		self.assertRaisesRegex(
			frappe.ValidationError,
			"POS sales are in",
			make_invoice,
			"Books Sales Invoice",
			party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			is_pos=1,
			conversion_rate=2,
		)

	def test_pos_invoice_keeps_rate_and_discount_when_profile_forbids(self):
		frappe.db.set_single_value(
			"Books POS Settings", {"pos_profile": None, "allow_rate_change": 0, "allow_discount_change": 0}
		)
		item = make_item(self.income.name, self.expense.name, standard_rate=100)
		for values, message in (
			({"price_list_rate": 90, "discount_percentage": 0}, "changing the rate"),
			({"price_list_rate": 100, "discount_percentage": 10}, "editing the discount"),
		):
			with self.subTest(values=values):
				invoice = frappe.get_doc(
					{
						"doctype": "Books Sales Invoice",
						"customer": self.party.name,
						"debit_to": self.receivable.name,
						"posting_date": nowdate(),
						"is_pos": 1,
						"items": [{"item_code": item.name, "qty": 1, **values}],
					}
				)
				with self.assertRaisesRegex(frappe.ValidationError, message):
					invoice.insert()

		frappe.db.set_single_value("Books POS Settings", {"allow_rate_change": 1, "allow_discount_change": 1})
		invoice.insert()

	def test_a_pos_sale_replaces_the_tax_rows_it_is_sent_when_profile_forbids_discounts(self):
		frappe.db.set_single_value(
			"Books POS Settings", {"pos_profile": None, "allow_rate_change": 1, "allow_discount_change": 0}
		)
		row = {"item_code": self.item.name, "qty": 1, "price_list_rate": 100}
		for tax in (
			{"charge_type": "Actual", "account_head": self.discount.name, "tax_amount": -60},
			{"charge_type": "On Net Total", "account_head": self.discount.name, "rate": -50},
		):
			with self.subTest(tax=tax):
				invoice = self._pos_sale(items=[row], taxes=[tax])
				self.assertEqual(self._taxes(invoice), {self.tax_account.name: 10})

		frappe.db.set_single_value("Books POS Settings", "allow_discount_change", 1)
		invoice = self._pos_sale(items=[row], taxes=[tax])
		self.assertEqual(self._taxes(invoice)[self.discount.name], -50)

	def test_a_pos_sale_takes_the_tax_templates_as_they_are_when_priced(self):
		frappe.db.set_single_value(
			"Books POS Settings", {"pos_profile": None, "allow_rate_change": 1, "allow_discount_change": 0}
		)
		row = {"item_code": self.item.name, "qty": 1, "price_list_rate": 100, "item_tax_template": ""}
		held = self._pos_sale(items=[row])
		self.assertEqual((held.taxes_and_charges, held.items[0].item_tax_template), (None, self.tax.name))

		service_tax = make_account("Service Tax", root_type="Liability", account_type="Tax").name
		template = frappe.get_doc(
			{
				"doctype": "Books Sales Taxes and Charges Template",
				"title": unique_name("Taxes"),
				"is_default": 1,
				"taxes": [{"charge_type": "On Net Total", "account_head": service_tax, "rate": 5}],
			}
		).insert()
		held.save()

		self.assertEqual(held.taxes_and_charges, template.name)
		self.assertEqual(
			sorted((tax.account_head, tax.tax_amount) for tax in held.taxes),
			sorted([(service_tax, 5), (self.tax_account.name, 10)]),
		)

	def test_a_held_pos_sale_takes_a_template_rate_edited_since(self):
		set_pos_accounts()
		open_shift(0)
		frappe.db.set_single_value(
			"Books POS Settings", {"pos_profile": None, "allow_rate_change": 1, "allow_discount_change": 0}
		)
		service_tax = make_account("Service Tax", root_type="Liability", account_type="Tax").name
		template = frappe.get_doc(
			{
				"doctype": "Books Sales Taxes and Charges Template",
				"title": unique_name("Taxes"),
				"is_default": 1,
				"taxes": [{"charge_type": "On Net Total", "account_head": service_tax, "rate": 5}],
			}
		).insert()
		held = self._pos_sale(items=[{"item_code": self.item.name, "qty": 1, "price_list_rate": 100}])
		self.assertEqual(self._taxes(held)[service_tax], 5)

		template.taxes[0].rate = 8
		template.save()

		held = frappe.get_doc(held.doctype, held.name)
		held.preview()
		self.assertEqual(self._taxes(held)[service_tax], 8)
		held = frappe.get_doc(held.doctype, held.name)
		held.submit()
		self.assertEqual(self._taxes(held)[service_tax], 8)

	def test_a_held_pos_sale_is_priced_at_todays_date(self):
		frappe.db.set_single_value(
			"Books POS Settings", {"pos_profile": None, "allow_rate_change": 1, "allow_discount_change": 0}
		)
		lower = make_tax(self.tax_account.name, rate=5)
		item = make_item(
			self.income.name,
			self.expense.name,
			taxes=[
				{"item_tax_template": self.tax.name},
				{"item_tax_template": lower.name, "valid_from": nowdate()},
			],
		)
		held = self._pos_sale(items=[{"item_code": item.name, "qty": 1, "price_list_rate": 100}])
		held.db_set("posting_date", add_days(nowdate(), -1))

		held = frappe.get_doc(held.doctype, held.name)
		held.preview()

		self.assertEqual((str(held.posting_date), held.items[0].item_tax_template), (nowdate(), lower.name))

	def _taxes(self, invoice):
		return {tax.account_head: tax.tax_amount for tax in invoice.taxes}

	def test_a_back_office_invoice_keeps_its_own_tax_rows_with_pos_on(self):
		frappe.db.set_single_value("Books Inventory Settings", "enable_point_of_sale", 1)
		frappe.db.set_single_value(
			"Books POS Settings", {"pos_profile": None, "allow_rate_change": 1, "allow_discount_change": 0}
		)
		row = {
			"item_code": self.item.name,
			"qty": 1,
			"price_list_rate": 100,
			"income_account": self.income.name,
		}
		freight = {"charge_type": "Actual", "account_head": self.discount.name, "tax_amount": 15}

		with self.set_user(ensure_user("books-user-invoice-taxes@example.com", "Books User")):
			invoice = make_invoice(
				"Books Sales Invoice",
				self.party.name,
				self.receivable.name,
				self.item.name,
				self.income.name,
				items=[row],
				taxes=[freight],
			)

		self.assertIn((self.discount.name, 15), [(tax.account_head, tax.tax_amount) for tax in invoice.taxes])

	def _pos_sale(self, **values):
		return frappe.get_doc(
			{
				"doctype": "Books Sales Invoice",
				"customer": self.party.name,
				"debit_to": self.receivable.name,
				"posting_date": nowdate(),
				"is_pos": 1,
				**values,
			}
		).insert()

	def test_pos_invoice_defaults_to_the_pos_customer_and_account(self):
		frappe.db.set_single_value(
			"Books POS Settings", {"pos_profile": None, "default_account": self.receivable.name}
		)
		frappe.db.set_single_value("Books Defaults", "pos_customer", self.party.name)
		invoice = frappe.get_doc(
			{
				"doctype": "Books Sales Invoice",
				"posting_date": nowdate(),
				"is_pos": 1,
				"items": [{"item_code": self.item.name, "qty": 1, "price_list_rate": 100}],
			}
		).insert()

		self.assertEqual((invoice.party, invoice.debit_to), (self.party.name, self.receivable.name))

	def test_a_new_pos_sale_previews_the_customer_of_the_pos_profile(self):
		profile = frappe.get_doc(
			{
				"doctype": "Books POS Profile",
				"name": unique_name("POS Profile"),
				"warehouse": "Stores",
				"customer": self.party.name,
			}
		).insert()
		frappe.db.set_single_value("Books POS Settings", "pos_profile", profile.name)
		frappe.db.set_single_value("Books Defaults", "pos_customer", make_customer(self.receivable.name).name)
		invoice = frappe.get_doc({"doctype": "Books Sales Invoice", "is_pos": 1})

		invoice.preview()

		self.assertEqual(invoice.party, self.party.name)

	def test_a_pos_row_picks_serial_numbers_again_when_its_quantity_no_longer_matches(self):
		enable_features()
		set_default_inventory_accounts()
		frappe.db.set_single_value("Books POS Settings", {"pos_profile": None, "warehouse": "Stores"})
		received = make_account("Received", root_type="Liability")
		item = make_item(self.income.name, received.name, is_stock_item=1, has_serial_no=1)
		serials = [unique_name("SN") for _serial in range(3)]
		seed_stock(item.name, quantity=3, rate=10, serial_number="\n".join(serials))
		row = {"name": "row-1", "item_code": item.name, "qty": 2, "serial_no": serials[0]}
		values = {"customer": self.party.name, "is_pos": 1, "items": [row]}

		def serial_numbers(**kwargs):
			invoice = frappe.get_doc({"doctype": "Books Sales Invoice", **values, "__islocal": 1})
			invoice.preview(**kwargs)
			return invoice.items[0].serial_no.splitlines()

		self.assertEqual(serial_numbers(), [serials[0]])
		self.assertEqual(len(serial_numbers(changed=["items.row-1.qty"])), 2)

	def test_invoice_bills_in_the_party_currency(self):
		currency = foreign_currency()
		party = make_customer(self.receivable.name, default_currency=currency)
		invoice = make_invoice(
			"Books Sales Invoice",
			party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			currency=company_currency(),
			conversion_rate=80,
		)

		self.assertEqual((invoice.currency, invoice.conversion_rate), (currency, 80))

	def test_foreign_currency_invoice_needs_an_exchange_rate(self):
		party = make_customer(self.receivable.name, default_currency=foreign_currency())
		with (
			patch("frappe_books.accounting.invoice.exchange_rate", return_value=None),
			self.assertRaisesRegex(frappe.ValidationError, "Set an exchange rate"),
		):
			make_invoice(
				"Books Sales Invoice", party.name, self.receivable.name, self.item.name, self.income.name
			)

	def test_company_currency_invoice_has_an_exchange_rate_of_one(self):
		invoice = make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			currency=foreign_currency(),
			conversion_rate=80,
		)

		self.assertEqual((invoice.currency, invoice.conversion_rate), (company_currency(), 1))

	def test_sales_invoice_needs_a_receivable_ledger_account(self):
		group = make_account("Receivables", account_type="Receivable", is_group=1)
		for account, message in ((self.income, "must be of type Receivable"), (group, "group account")):
			with self.subTest(message=message), self.assertRaisesRegex(frappe.ValidationError, message):
				make_invoice(
					"Books Sales Invoice", self.party.name, account.name, self.item.name, self.income.name
				)

	def test_pos_invoice_needs_an_open_shift(self):
		set_pos_accounts()
		invoice = make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			is_pos=1,
		)

		self.assertRaisesRegex(frappe.ValidationError, "Open a POS shift", invoice.submit)
		open_shift(0)
		invoice.reload().submit()

	def _make_invoice(self):
		return make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
		)
