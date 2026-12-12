import random

import frappe
from frappe.tests import IntegrationTestCase

from frappe_books.inventory.barcodes import scan_barcode
from frappe_books.tests.accounting import ensure_user, make_account, make_item

SCALE = {"weight_enabled_barcode": 1, "check_digits": 21, "item_code_digits": 5, "item_weight_digits": 5}


class IntegrationTestBarcodes(IntegrationTestCase):
	def setUp(self):
		income = make_account("Scan Sales", root_type="Income", account_type="Income Account")
		expense = make_account("Scan Expense", root_type="Expense", account_type="Expense Account")
		self.accounts = (income.name, expense.name)
		self.rice_code, self.eggs_code = (str(random.randint(10000, 99999)) for _code in range(2))
		self.long_code = str(random.randint(10**11, 10**12 - 1))
		self.rice = make_item(
			income.name,
			expense.name,
			stock_uom="Kg",
			barcodes=[{"barcode": self.rice_code}, {"barcode": self.long_code}],
		)
		self.eggs = make_item(income.name, expense.name, barcodes=[{"barcode": self.eggs_code}])
		frappe.db.set_single_value("Books POS Settings", SCALE)

	def test_a_scale_barcode_adds_its_weight_in_kilograms_for_kg_items(self):
		self.assertEqual(
			scan_barcode(f"21{self.rice_code}01500"),
			{"item_code": self.rice.name, "qty": 1.5, "is_stock_quantity": 1},
		)
		self.assertEqual(
			scan_barcode(f"21{self.eggs_code}00012"),
			{"item_code": self.eggs.name, "qty": 12, "is_stock_quantity": 1},
		)

	def test_other_codes_match_a_barcode_or_an_item_exactly(self):
		for code, item in ((self.long_code, self.rice), (f" {self.eggs.name.lower()} ", self.eggs)):
			with self.subTest(code=code):
				self.assertEqual(
					scan_barcode(code), {"item_code": item.name, "qty": 1, "is_stock_quantity": 0}
				)
		self.assertEqual(scan_barcode(self.eggs.name[:-1]), {})

	def test_a_code_does_not_match_the_same_letters_with_accents(self):
		code = f"CAFÉ{random.randint(10000, 99999)}"
		make_item(*self.accounts, barcodes=[{"barcode": code}])

		self.assertEqual(scan_barcode(code.replace("É", "E")), {})

	def test_a_barcode_wins_over_an_item_named_like_it(self):
		make_item(*self.accounts, item_code=self.long_code)

		self.assertEqual(scan_barcode(self.long_code)["item_code"], self.rice.name)

	def test_a_scale_barcode_is_read_only_when_pos_settings_weigh(self):
		frappe.db.set_single_value("Books POS Settings", "weight_enabled_barcode", 0)

		self.assertEqual(scan_barcode(f"21{self.rice_code}01500"), {})

	def test_a_scan_needs_the_right_to_read_items(self):
		with self.set_user(ensure_user("scan-no-role@example.com")):
			self.assertRaises(frappe.PermissionError, scan_barcode, self.long_code)
