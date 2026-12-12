from decimal import Decimal

import frappe
from frappe.tests import IntegrationTestCase

from frappe_books.returns import map_return
from frappe_books.tests.accounting import (
	foreign_currency,
	ledger_entries,
	make_account,
	make_customer,
	make_item,
	make_supplier,
	make_tax,
	unique_name,
)

NO_FOLLOW_UPS = {"make_auto_payment": 0, "make_auto_stock_transfer": 0}


class IntegrationTestInvoiceTaxes(IntegrationTestCase):
	def setUp(self):
		self.receivable = make_account("Receivable", account_type="Receivable").name
		self.income = make_account("Sales", root_type="Income", account_type="Income Account").name
		self.expense = make_account("Purchases", root_type="Expense", account_type="Expense Account").name
		self.vat = make_account("VAT", root_type="Liability", account_type="Tax").name
		self.freight = make_account("Freight", root_type="Expense", account_type="Expense Account").name
		self.customer = make_customer(self.receivable).name
		# 400 at an item template of 5%, 250 without one.
		self.taxed_item = make_item(self.income, self.expense, make_tax(self.vat, 5).name, standard_rate=400)
		self.item = make_item(self.income, self.expense, standard_rate=250)
		# Tests in a class share a transaction, and one of them makes a default template.
		frappe.db.set_value("Books Sales Taxes and Charges Template", {"is_default": 1}, "is_default", 0)

	def test_a_template_fills_the_rows_and_an_item_template_overrides_their_rate(self):
		template = self.make_template(
			[
				{"charge_type": "On Net Total", "account_head": self.vat, "rate": 10},
				{"charge_type": "Actual", "account_head": self.freight, "tax_amount": 25},
				{"charge_type": "On Previous Row Total", "account_head": self.freight, "rate": 1},
			]
		)
		invoice = self.make_invoice(taxes_and_charges=template)
		# 800 at 5% and 250 at 10% is 65; freight 25 is shared 800:250; 1% of each running total.
		self.assertEqual(
			[(tax.charge_type, tax.tax_amount, tax.total, tax.row_id) for tax in invoice.taxes],
			[
				("On Net Total", Decimal("65"), Decimal("1115"), None),
				("Actual", Decimal("25"), Decimal("1140"), None),
				("On Previous Row Total", Decimal("11.4"), Decimal("1151.4"), "2"),
			],
		)
		self.assertEqual(invoice.total_taxes_and_charges, Decimal("101.4"))
		self.assertEqual(invoice.grand_total, Decimal("1151.4"))

	def test_rows_the_item_templates_add_tax_only_their_items(self):
		invoice = self.make_invoice()
		[tax] = invoice.taxes
		self.assertEqual(
			(tax.charge_type, tax.account_head, tax.rate, tax.set_by_item_tax_template),
			("On Net Total", self.vat, 5, 1),
		)
		self.assertEqual(tax.tax_amount, Decimal("40"))
		details = {(row.item_row, row.rate, row.amount) for row in invoice.item_wise_tax_details}
		self.assertEqual(details, {(invoice.items[0].name, 5, 40)})

	def test_a_disabled_template_cannot_apply(self):
		rows = [{"charge_type": "On Net Total", "account_head": self.vat, "rate": 10}]
		with self.assertRaisesRegex(frappe.ValidationError, "is disabled"):
			self.make_invoice(taxes_and_charges=self.make_template(rows, disabled=1))

		template = self.make_template(rows)
		invoice = self.make_invoice(taxes_and_charges=template)
		frappe.db.set_value("Books Sales Taxes and Charges Template", template, "disabled", 1)
		with self.assertRaisesRegex(frappe.ValidationError, "is disabled"):
			invoice.submit()

	def test_item_wise_details_add_up_to_their_tax(self):
		item = make_item(self.income, self.expense, standard_rate=33.33)
		template = self.make_template(
			[{"charge_type": "On Net Total", "account_head": self.vat, "rate": 7.25}]
		)
		# Each row's 2.416425 rounds to 2.42, but the tax of 99.99 is 7.25.
		invoice = self.make_invoice(taxes_and_charges=template, items=[self.row(item)] * 3)
		[tax] = invoice.taxes
		self.assertEqual(tax.tax_amount, Decimal("7.25"))
		self.assertEqual(sum(row.amount for row in invoice.item_wise_tax_details), Decimal("7.25"))

	def test_item_wise_details_add_up_to_the_entry_of_rows_on_one_account(self):
		charge = {"charge_type": "Actual", "account_head": self.freight, "tax_amount": 0.01}
		customer = make_customer(self.receivable, default_currency=foreign_currency()).name
		# Each charge is 0.014 in the company currency, but the ledger posts their 0.02 as 0.03.
		invoice = self.make_invoice(
			customer=customer, conversion_rate=1.4, items=[self.row(self.item)], taxes=[charge, charge]
		)
		invoice.submit()
		credits = {account: credit for account, _debit, credit in self.ledger(invoice)}
		self.assertEqual(Decimal(str(credits[self.freight])), Decimal("0.03"))
		self.assertEqual(sum(row.amount for row in invoice.item_wise_tax_details), Decimal("0.03"))

	def test_an_actual_charge_on_rows_without_value_goes_to_the_last_row(self):
		charge = {"charge_type": "Actual", "account_head": self.freight, "tax_amount": 25}
		row = {**self.row(self.item), "discount_percentage": 100}
		invoice = self.make_invoice(items=[row, row], taxes=[charge])
		details = [(row.item_row, row.amount) for row in invoice.item_wise_tax_details]
		self.assertEqual(details, [(invoice.items[1].name, 25)])

	def test_a_previous_row_charge_refers_to_the_row_before_unless_told(self):
		rows = [
			{"charge_type": "Actual", "account_head": self.freight, "tax_amount": 100},
			{"charge_type": "On Previous Row Amount", "account_head": self.vat, "rate": 10},
		]
		invoice = self.make_invoice(taxes_and_charges=self.make_template(rows), items=[self.row(self.item)])
		self.assertEqual(invoice.taxes[1].row_id, "1")
		self.assertEqual(invoice.taxes[1].tax_amount, Decimal("10"))

		first = [{"charge_type": "On Previous Row Total", "account_head": self.vat, "rate": 10}]
		with self.assertRaises(frappe.ValidationError):
			self.make_template(first)
		late = [{**rows[0]}, {**rows[1], "row_id": "2"}]
		with self.assertRaises(frappe.ValidationError):
			self.make_template(late)

	def test_a_changed_template_replaces_the_rows_and_a_new_invoice_starts_with_the_default(self):
		default = self.make_template(
			[{"charge_type": "Actual", "account_head": self.freight, "tax_amount": 25}], is_default=1
		)
		other = self.make_template([{"charge_type": "On Net Total", "account_head": self.vat, "rate": 10}])
		invoice = self.make_invoice(items=[self.row(self.item)])
		self.assertEqual(invoice.taxes_and_charges, default)
		self.assertEqual([tax.account_head for tax in invoice.taxes], [self.freight])

		invoice.taxes_and_charges = other
		invoice.save()
		self.assertEqual([(tax.account_head, tax.tax_amount) for tax in invoice.taxes], [(self.vat, 25)])

	def test_a_template_row_keeps_only_the_value_its_type_takes(self):
		name = self.make_template(
			[
				{"charge_type": "On Net Total", "account_head": self.vat, "rate": 10, "tax_amount": 7},
				{"charge_type": "Actual", "account_head": self.freight, "rate": 5, "tax_amount": 25},
			]
		)

		rows = frappe.get_doc("Books Sales Taxes and Charges Template", name).taxes
		self.assertEqual([(row.rate, row.tax_amount) for row in rows], [(10, 0), (0, 25)])

	def test_a_return_gives_back_its_actual_charges(self):
		template = self.make_template(
			[{"charge_type": "Actual", "account_head": self.freight, "tax_amount": 25}]
		)
		invoice = self.make_invoice(taxes_and_charges=template, items=[self.row(self.item)]).submit()
		credit_note = map_return(invoice.doctype, invoice.name).update(NO_FOLLOW_UPS).insert()
		self.assertEqual(credit_note.is_return, 1)
		self.assertEqual(credit_note.taxes[0].tax_amount, Decimal("-25"))
		self.assertEqual(credit_note.grand_total, Decimal("-275"))

	def test_a_negative_actual_charge_is_a_rebate_and_a_return_gives_it_back(self):
		rebate = [{"charge_type": "Actual", "account_head": self.freight, "tax_amount": -25}]
		invoice = self.make_invoice(taxes=rebate, items=[self.row(self.item)]).submit()
		self.assertEqual((invoice.taxes[0].tax_amount, invoice.grand_total), (Decimal("-25"), Decimal("225")))
		self.assertIn((self.freight, 25, 0), self.ledger(invoice))

		credit_note = map_return(invoice.doctype, invoice.name).update(NO_FOLLOW_UPS).insert().submit()
		self.assertEqual(
			(credit_note.taxes[0].tax_amount, credit_note.grand_total), (Decimal("25"), Decimal("-225"))
		)
		self.assertIn((self.freight, 0, 25), self.ledger(credit_note))

	def test_a_rebate_cannot_take_the_total_below_zero(self):
		rebate = [{"charge_type": "Actual", "account_head": self.freight, "tax_amount": -300}]
		with self.assertRaisesRegex(frappe.ValidationError, "cannot make the grand total negative"):
			self.make_invoice(taxes=rebate, items=[self.row(self.item)])

	def test_taxes_post_only_to_tax_charge_income_or_expense_accounts(self):
		cash = make_account("Till", account_type="Cash").name
		equity = make_account("Owner Capital", root_type="Equity").name
		for account in (cash, equity):
			rows = [{"charge_type": "On Net Total", "account_head": account, "rate": 10}]
			with self.subTest(account=account):
				with self.assertRaisesRegex(frappe.ValidationError, "Row #1: Account Head must be of type"):
					self.make_invoice(taxes=rows)
				with self.assertRaisesRegex(frappe.ValidationError, "Row #1: Account Head must be of type"):
					self.make_template(rows)

	def test_a_gst_account_takes_a_rate_not_an_actual_charge(self):
		frappe.db.set_value("Books Account", self.vat, "gst_head", "CGST")
		rows = [{"charge_type": "Actual", "account_head": self.vat, "tax_amount": 90}]
		message = "Row #1: Charge type cannot be Actual for the GST account"
		with self.assertRaisesRegex(frappe.ValidationError, message):
			self.make_invoice(taxes=rows, items=[self.row(self.item)])
		with self.assertRaisesRegex(frappe.ValidationError, message):
			self.make_template(rows)

	def test_a_return_gives_back_an_actual_charge_its_original_made_on_a_gst_account(self):
		rows = [{"charge_type": "Actual", "account_head": self.vat, "tax_amount": 90}]
		invoice = self.make_invoice(taxes=rows, items=[self.row(self.item)]).submit()
		# The account took a GST head after the invoice was submitted.
		frappe.db.set_value("Books Account", self.vat, "gst_head", "CGST")

		credit_note = map_return(invoice.doctype, invoice.name).update(NO_FOLLOW_UPS).insert()

		self.assertEqual(credit_note.taxes[0].tax_amount, Decimal("-90"))

	def test_a_return_gives_back_what_earlier_returns_left_of_an_actual_charge(self):
		invoice = self.make_gst_charged_invoice()
		self.partial_return(invoice, -60).submit()

		credit_note = self.partial_return(invoice)

		self.assertEqual(credit_note.taxes[0].tax_amount, Decimal("-30"))

	def test_returns_cannot_give_back_more_than_the_actual_charge_on_a_gst_account(self):
		invoice = self.make_gst_charged_invoice()
		self.partial_return(invoice).submit()

		message = "Row #1: Returns against .* cannot give back more than its Actual charge on"
		with self.assertRaisesRegex(frappe.ValidationError, message):
			self.partial_return(invoice, -90)

	def test_a_return_after_an_over_refund_gives_back_none_of_the_actual_charge(self):
		rows = [{"charge_type": "Actual", "account_head": self.vat, "tax_amount": 90}]
		invoice = self.make_invoice(taxes=rows, items=[self.row(self.item, 3)]).submit()
		# A return made before Actual charges on GST accounts were capped gave back more than the charge.
		self.partial_return(invoice, -100).submit()
		frappe.db.set_value("Books Account", self.vat, "gst_head", "CGST")

		credit_note = self.partial_return(invoice)

		self.assertEqual(credit_note.taxes[0].tax_amount, 0)

	def test_purchase_rows_add_to_the_total(self):
		payable = make_account("Payable", root_type="Liability", account_type="Payable").name
		invoice = frappe.get_doc(
			{
				"doctype": "Books Purchase Invoice",
				"supplier": make_supplier(payable).name,
				"items": [self.row(self.taxed_item)],
				**NO_FOLLOW_UPS,
			}
		).insert()
		self.assertEqual((invoice.taxes[0].category, invoice.taxes[0].add_deduct_tax), ("Total", "Add"))
		invoice.taxes[0].add_deduct_tax = "Deduct"
		with self.assertRaises(frappe.ValidationError):
			invoice.save()

	def make_invoice(self, **values):
		values.setdefault("items", [self.row(self.taxed_item, 2), self.row(self.item)])
		return frappe.get_doc(
			{"doctype": "Books Sales Invoice", "customer": self.customer, **NO_FOLLOW_UPS, **values}
		).insert()

	def make_gst_charged_invoice(self):
		"""Three units with an Actual charge of 90 on an account that took a GST head after."""
		rows = [{"charge_type": "Actual", "account_head": self.vat, "tax_amount": 90}]
		invoice = self.make_invoice(taxes=rows, items=[self.row(self.item, 3)]).submit()
		frappe.db.set_value("Books Account", self.vat, "gst_head", "CGST")
		return invoice

	@staticmethod
	def partial_return(invoice, charge=None):
		"""A saved return of one unit, giving back `charge` instead of what the mapper maps."""
		credit_note = map_return(invoice.doctype, invoice.name).update(NO_FOLLOW_UPS)
		credit_note.items[0].qty = -1
		if charge is not None:
			credit_note.taxes[0].tax_amount = charge
		return credit_note.insert()

	@staticmethod
	def ledger(invoice):
		return [(row.account, row.debit, row.credit) for row in ledger_entries(invoice.doctype, invoice.name)]

	def make_template(self, taxes, **values):
		return (
			frappe.get_doc(
				{
					"doctype": "Books Sales Taxes and Charges Template",
					"title": unique_name("Taxes"),
					"taxes": taxes,
					**values,
				}
			)
			.insert()
			.name
		)

	@staticmethod
	def row(item, qty=1):
		return {"item_code": item.name, "qty": qty}
