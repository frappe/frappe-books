# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# See license.txt

import frappe
from frappe.tests import IntegrationTestCase

from frappe_books.tests.accounting import make_account, make_tax, root_group


class IntegrationTestBooksItemTaxTemplate(IntegrationTestCase):
	def test_tax_rows_take_ledger_accounts_only(self):
		group = root_group("Liability")
		ledger = make_account("Output Tax", root_type="Liability", account_type="Tax").name
		self.assertRaisesRegex(frappe.ValidationError, "cannot be the group account", make_tax, group)

		tax = make_tax(ledger)
		tax.taxes[0].payment_account = group
		self.assertRaisesRegex(frappe.ValidationError, "Group account", tax.save)

	def test_tax_account_cannot_repeat(self):
		account = make_account("Output Tax", root_type="Liability", account_type="Tax").name
		tax = make_tax(account)
		tax.append("taxes", {"tax_type": account, "tax_rate": 5})
		self.assertRaisesRegex(frappe.ValidationError, "entered twice", tax.save)
