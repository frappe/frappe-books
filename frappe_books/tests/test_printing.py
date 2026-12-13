"""Frappe print formats for Books documents."""

from decimal import Decimal
from urllib.parse import quote, unquote

import frappe
from bs4 import BeautifulSoup
from frappe.contacts.doctype.address.address import get_address_display
from frappe.tests import IntegrationTestCase
from frappe.utils import money_in_words, nowdate
from frappe.utils.pdf import get_print_format_styles
from frappe.utils.print_utils import get_print

from frappe_books.accounting.money import company_currency
from frappe_books.frappe_books.doctype.books_defaults.books_defaults import (
	PRINT_FORMAT_FIELDS,
	set_print_formats,
)
from frappe_books.frappe_books.doctype.books_delivery_note.test_books_delivery_note import make_batch
from frappe_books.frappe_books.doctype.books_print_settings.books_print_settings import set_font
from frappe_books.patches import make_logos_public
from frappe_books.printing import (
	books_format,
	default_print_format,
	get_print_hints,
	get_print_settings,
	get_print_totals,
	preview_print_format,
	set_default_print_format,
)
from frappe_books.reports.gst import place_of_supply
from frappe_books.returns import map_return
from frappe_books.setup_service import _update_print_settings
from frappe_books.tests.accounting import (
	ensure_user,
	make_account,
	make_address,
	make_customer,
	make_invoice,
	make_item,
	make_supplier,
	make_tax,
	set_company_value,
	unique_name,
)
from frappe_books.tests.test_units import make_uom

MANAGER = "books-print-manager@example.com"
USER = "books-print-user@example.com"
SYSTEM_MANAGER = "books-print-system-manager@example.com"
WEBSITE_USER = "books-print-website@example.com"


class IntegrationTestPrinting(IntegrationTestCase):
	def setUp(self):
		self.receivable = make_account("Print Receivable", account_type="Receivable")
		self.income = make_account("Print Sales", root_type="Income", account_type="Income Account")
		self.expense = make_account("Print Expense", root_type="Expense", account_type="Expense Account")
		self.cash = make_account("Print Cash", account_type="Cash")
		set_company_value("default_discount_account", self.expense.name)
		self.party = make_customer(self.receivable.name)
		self.tax_account = make_account("Print Tax", root_type="Liability", account_type="Tax")
		self.item = make_item(self.income.name, self.expense.name, make_tax(self.tax_account.name).name)

	def test_built_in_formats_render_invoice_and_payment(self):
		invoice = self.make_invoice()
		payment = self.make_payment({invoice: 99})
		grand_total = books_format(invoice.grand_total, "Currency", invoice.currency)

		for doc, print_format, expected in (
			(invoice, "Business - Sales Invoice", grand_total),
			(invoice, "Business-POS - Sales Invoice", "Thank you! Please visit again."),
			(payment, "Business - Payment", "Paid Amount"),
		):
			with self.subTest(print_format=print_format):
				html = get_print(doc.doctype, doc.name, print_format=print_format)

				self.assertIn(doc.name, html)
				self.assertIn(self.party.name, html)
				self.assertIn(expected, html)
				# Jinja prints an undefined name back as its tag.
				self.assertNotIn("{{", html)

	def test_built_in_formats_render_receipts_stock_entries_and_journal_entries(self):
		received = make_account("Print Received", root_type="Liability").name
		payable = make_account("Print Payable", root_type="Liability", account_type="Payable").name
		item = make_item(self.income.name, received, is_stock_item=1).name
		receipt = frappe.get_doc(
			{
				"doctype": "Books Purchase Receipt",
				"supplier": make_supplier(payable).name,
				"items": [{"item_code": item, "warehouse": "Stores", "qty": 2, "rate": 10}],
			}
		).insert()
		movement = frappe.get_doc(
			{
				"doctype": "Books Stock Entry",
				"purpose": "Material Receipt",
				"items": [{"item_code": item, "t_warehouse": "Stores", "qty": 2, "basic_rate": 10}],
			}
		).insert()
		journal_entry = frappe.get_doc(
			{
				"doctype": "Books Journal Entry",
				"posting_date": nowdate(),
				"user_remark": "Printed remark",
				"accounts": [
					{"account": self.cash.name, "debit_in_account_currency": 40},
					{"account": self.income.name, "credit_in_account_currency": 40},
				],
			}
		).insert()

		for doc, print_format, expected in (
			(receipt, "Business - Purchase Receipt", receipt.supplier),
			(movement, "Business - Stock Entry", "Material Receipt"),
			(journal_entry, "Business - Journal Entry", "Printed remark"),
		):
			with self.subTest(print_format=print_format):
				html = get_print(doc.doctype, doc.name, print_format=print_format)
				self.assertIn(doc.name, html)
				self.assertIn(expected, html)
				self.assertNotIn("{{", html)

	def test_built_in_invoice_formats_print_item_names(self):
		frappe.db.set_value("Books Item", self.item.name, "item_name", "Printed Item Name")
		invoice = self.make_invoice()

		for print_format in ("Business - Sales Invoice", "Business-POS - Sales Invoice"):
			with self.subTest(print_format=print_format):
				html = get_print(invoice.doctype, invoice.name, print_format=print_format)
				self.assertIn("Printed Item Name", html)

	def test_delivery_note_prints_each_row_batch_and_serial_numbers(self):
		received = make_account("Print Received", root_type="Liability").name
		batch_item = make_item(self.income.name, received, is_stock_item=1, has_batch_no=1).name
		serial_item = make_item(self.income.name, received, is_stock_item=1, has_serial_no=1).name
		batch = make_batch(batch_item)
		serials = [unique_name("PSN") for _ in range(2)]
		row = {"warehouse": "Stores", "rate": 10}
		shipment = frappe.get_doc(
			{
				"doctype": "Books Delivery Note",
				"customer": self.party.name,
				"items": [
					{**row, "item_code": batch_item, "qty": 1, "batch_no": batch},
					{**row, "item_code": serial_item, "qty": 2, "serial_no": "\n".join(serials)},
				],
			}
		).insert()

		html = get_print(shipment.doctype, shipment.name, print_format="Business - Delivery Note")

		self.assertIn(f"Batch: {batch}", html)
		self.assertIn(f"Serial No: {', '.join(serials)}", html)

	def test_receipt_prints_redeemed_points_below_the_grand_total_they_pay(self):
		invoice = self.make_invoice()
		frappe.db.set_value(invoice.doctype, invoice.name, "loyalty_amount", 20)

		html = get_print(invoice.doctype, invoice.name, print_format="Business-POS - Sales Invoice")

		self.assertLess(html.index("Grand Total"), html.index("Loyalty Amount"))

	def test_built_in_formats_set_their_borderless_pdf_page(self):
		invoice = self.make_invoice()

		for print_format, width, height in (
			("Business - Sales Invoice", "21cm", "29.7cm"),
			("Business-POS - Sales Invoice", "8cm", "22cm"),
		):
			with self.subTest(print_format=print_format):
				html = get_print(invoice.doctype, invoice.name, print_format=print_format)
				styles = get_print_format_styles(BeautifulSoup(html, "html.parser"))
				options = {style.name: style.value for style in styles}

				self.assertEqual(options["page-width"], width)
				self.assertEqual(options["page-height"], height)
				self.assertEqual(options["margin-left"], "0")
				self.assertEqual(options["margin-top"], "0")

	def test_invoice_formats_print_the_rate_per_unit_of_the_quantity(self):
		box = make_uom("Box")
		item = make_item(self.income.name, self.expense.name, uoms=[{"uom": box, "conversion_factor": 50}])
		customer = make_customer(self.receivable.name).name
		payable = make_account("Print Payable", root_type="Liability", account_type="Payable").name
		supplier = make_supplier(payable).name
		# 62 a piece is 3100 a box of 50.
		row = {"item_code": item.name, "uom": box, "qty": 6, "price_list_rate": 3100}
		for doctype, print_format, values in (
			("Books Sales Invoice", "Business - Sales Invoice", {"customer": customer}),
			("Books Sales Invoice", "Business-POS - Sales Invoice", {"customer": customer}),
			("Books Quotation", "Business - Quotation", {"party_name": customer}),
			(
				"Books Purchase Invoice",
				"Business - Purchase Invoice",
				{"supplier": supplier, "credit_to": payable},
			),
		):
			with self.subTest(print_format=print_format):
				doc = frappe.get_doc({"doctype": doctype, "items": [row], **values}).insert()
				html = get_print(doctype, doc.name, print_format=print_format)

				self.assertIn(books_format(3100, "Currency", doc.currency), html)
				self.assertNotIn(books_format(62, "Currency", doc.currency), html)

	def test_invoice_rows_print_their_amount_before_the_discount(self):
		row = {"item_code": self.item.name, "qty": 3, "price_list_rate": 100, "discount_percentage": 10}
		invoice = frappe.get_doc(
			{"doctype": "Books Sales Invoice", "customer": self.party.name, "items": [row]}
		).insert()

		for print_format in ("Business - Sales Invoice", "Business-POS - Sales Invoice"):
			with self.subTest(print_format=print_format):
				html = get_print(invoice.doctype, invoice.name, print_format=print_format)

				self.assertIn(books_format(300, "Currency", invoice.currency), html)
				self.assertNotIn(books_format(270, "Currency", invoice.currency), html)

	def test_returns_print_as_notes_against_their_invoice(self):
		frappe.db.set_single_value("Books Accounting Settings", "enable_invoice_returns", 1)
		payable = make_account("Print Payable", root_type="Liability", account_type="Payable").name
		supplier = make_supplier(payable).name
		purchase = make_invoice(
			"Books Purchase Invoice", supplier, payable, self.item.name, self.expense.name
		).submit()
		for invoice, print_format, invoice_title, note_title in (
			(self.make_invoice(), "Business - Sales Invoice", "Sales Invoice", "Credit Note"),
			(self.make_invoice(), "Business-POS - Sales Invoice", "Invoice", "Credit Note"),
			(purchase, "Business - Purchase Invoice", "Purchase Invoice", "Debit Note"),
		):
			with self.subTest(print_format=print_format):
				note = map_return(invoice.doctype, invoice.name).insert()
				html = get_print(note.doctype, note.name, print_format=print_format)

				self.assertIn(f">{note_title}<", html)
				self.assertNotIn(f">{invoice_title}<", html)
				self.assertIn(f"Against {invoice.name}", html)

	def test_gst_invoice_prints_its_place_of_supply_and_tax_rates(self):
		frappe.db.set_single_value("Books Accounting Settings", "gstin", "27AAACB1234A1ZJ")
		address = make_address(state="Karnataka").name
		self.party = make_customer(self.receivable.name, customer_primary_address=address)
		invoice = self.make_invoice()

		for print_format in ("Business - Sales Invoice", "Business-POS - Sales Invoice"):
			with self.subTest(print_format=print_format):
				html = get_print(invoice.doctype, invoice.name, print_format=print_format)

				self.assertIn("Place of Supply", html)
				self.assertIn("Karnataka", html)
				self.assertIn(f"{self.tax_account.name} 10%", html)

	def test_in_state_tax_gives_a_party_with_no_address_the_company_state(self):
		frappe.db.set_single_value("Books Accounting Settings", "gstin", "27AAACB1234A1ZJ")
		frappe.db.set_value("Books Account", self.tax_account.name, "gst_head", "CGST")

		self.assertEqual(place_of_supply(self.make_invoice()), "Maharashtra")

	def test_a_quote_to_a_lead_prints_the_lead_as_its_party(self):
		lead = frappe.get_doc({"doctype": "Books Lead", "lead_name": unique_name("Print Lead")}).insert()
		quote = frappe.get_doc(
			{
				"doctype": "Books Quotation",
				"quotation_to": "Books Lead",
				"party_name": lead.name,
				"items": [{"item_code": self.item.name, "qty": 1, "price_list_rate": 10}],
			}
		).insert()
		html = get_print(quote.doctype, quote.name, print_format="Business - Quotation")

		self.assertIn("<th>Lead</th>", html)
		self.assertNotIn("<th>Customer</th>", html)

	def test_invoice_prints_the_hsn_code_with_its_leading_zero(self):
		item = make_item(self.income.name, self.expense.name, gst_hsn_code="0902")
		invoice = make_invoice(
			"Books Sales Invoice", self.party.name, self.receivable.name, item.name, self.income.name
		)
		html = get_print(invoice.doctype, invoice.name, print_format="Business - Sales Invoice")

		self.assertIn(">0902</td>", html)

	def test_built_in_formats_print_their_doctype(self):
		formats = dict(
			frappe.get_all(
				"Print Format",
				filters={"module": "Frappe Books", "standard": "Yes"},
				fields=["name", "doc_type"],
				as_list=True,
			)
		)

		self.assertEqual(
			formats,
			{
				"Business - Quotation": "Books Quotation",
				"Business - Sales Invoice": "Books Sales Invoice",
				"Business - Purchase Invoice": "Books Purchase Invoice",
				"Business - Payment": "Books Payment Entry",
				"Business - Delivery Note": "Books Delivery Note",
				"Business - Purchase Receipt": "Books Purchase Receipt",
				"Business - Stock Entry": "Books Stock Entry",
				"Business - Journal Entry": "Books Journal Entry",
				"Business-POS - Sales Invoice": "Books Sales Invoice",
			},
		)

	def test_books_format_follows_books_system_settings(self):
		settings = {"locale": "en-IN", "date_format": "MMM d, y"}
		with (
			self.change_settings("Books System Settings", settings),
			self.change_settings("System Settings", currency_precision="2"),
		):
			self.assertEqual(books_format(1234567.125, "Currency", "INR"), "₹ 12,34,567.13")
			self.assertEqual(books_format("2026-09-30 13:45:00", "Date"), "Sep 30, 2026")
			self.assertEqual(books_format(None, "Currency"), "")

		with (
			self.change_settings("Books System Settings", locale="de-DE"),
			self.change_settings("System Settings", currency_precision="1"),
		):
			self.assertEqual(books_format(1234.56, "Currency", "EUR"), "€ 1.234,6")

	def test_books_format_shows_a_float_as_desk_shows_a_read_only_float(self):
		with (
			self.change_settings("Books System Settings", locale="en-IN"),
			self.change_settings("System Settings", currency_precision="0"),
		):
			for float_precision, number in (("4", "1,23,456.5000"), ("", "1,23,456.500")):
				with self.change_settings("System Settings", float_precision=float_precision):
					self.assertEqual(books_format(123456.5, "Float"), number)
			self.assertEqual(books_format(10, "Float"), "10")

	def test_print_settings_show_the_company_address_and_gstin(self):
		address = make_address(address_line1="12 MG Road", city="Mumbai")
		frappe.db.set_single_value("Books Print Settings", "address", address.name)
		frappe.db.set_single_value("Books Accounting Settings", "gstin", "27AAACB1234A1ZJ")

		settings = get_print_settings()

		self.assertEqual(settings["address"], get_address_display(address.name))
		self.assertIn("12 MG Road", settings["address"])
		self.assertEqual(settings["gstin"], "27AAACB1234A1ZJ")

	def test_built_in_formats_escape_the_logo_url(self):
		logo = make_file("png", file_name='logo" onerror="alert(1)').file_url
		frappe.db.set_single_value("Books Print Settings", {"logo": logo, "display_logo": 1})
		invoice = self.make_invoice()

		for print_format in ("Business - Sales Invoice", "Business-POS - Sales Invoice"):
			with self.subTest(print_format=print_format):
				html = get_print(invoice.doctype, invoice.name, print_format=print_format)
				image = BeautifulSoup(html, "html.parser").select_one("img.books-logo")

				self.assertEqual(image["src"], quote(logo, safe="/"))
				self.assertNotIn("onerror", image.attrs)

	def test_print_settings_encode_the_logo_url_for_formats_that_do_not_escape_it(self):
		logo = make_file("png", file_name='Acme "Blue"').file_url
		frappe.db.set_single_value("Books Print Settings", "logo", logo)

		html = frappe.render_template('<img src="{{ print.logo }}">', {"print": get_print_settings()})
		image = BeautifulSoup(html, "html.parser").img

		self.assertEqual(image.attrs, {"src": quote(logo, safe="/")})
		# The web server decodes the URL back to the uploaded file.
		self.assertEqual(unquote(image["src"]), logo)

	def test_patch_makes_a_private_logo_public(self):
		private = make_file("png", is_private=1).file_url
		for doctype in make_logos_public.LOGO_DOCTYPES:
			frappe.db.set_single_value(doctype, "logo", private)

		make_logos_public.execute()

		logo = frappe.db.get_single_value("Books Print Settings", "logo")
		self.assertTrue(logo.startswith("/files/"))
		self.assertEqual(frappe.db.get_single_value("Books Setup Wizard", "logo"), logo)
		self.assertEqual(get_print_settings()["logo"], quote(logo, safe="/"))

	def test_patch_leaves_an_attachment_of_another_document_private(self):
		attachment = make_file("png", is_private=1)
		attachment.db_set({"attached_to_doctype": "Books Customer", "attached_to_name": self.party.name})
		frappe.db.set_single_value("Books Print Settings", "logo", attachment.file_url)

		make_logos_public.execute()

		self.assertEqual(frappe.db.get_single_value("Books Print Settings", "logo"), attachment.file_url)
		self.assertTrue(frappe.db.get_value("File", attachment.name, "is_private"))

	def test_patch_leaves_a_logo_that_must_stay_private(self):
		private = make_file("png", is_private=1)
		private.db_set(
			{"attached_to_doctype": "Books Print Settings", "attached_to_name": "Books Print Settings"}
		)
		frappe.db.set_single_value("Books Print Settings", "logo", private.file_url)
		meta = frappe.get_meta("Books Print Settings")
		meta.force_private_attachments = 1
		self.addCleanup(setattr, meta, "force_private_attachments", 0)

		make_logos_public.execute()

		self.assertEqual(frappe.db.get_single_value("Books Print Settings", "logo"), private.file_url)

	def test_patch_leaves_a_logo_another_document_shares_private(self):
		logo = make_file("png", is_private=1)
		attachment = frappe.get_doc(
			{
				"doctype": "File",
				"file_url": logo.file_url,
				"is_private": 1,
				"attached_to_doctype": "Books Customer",
				"attached_to_name": self.party.name,
			}
		).insert(ignore_permissions=True)
		frappe.db.set_single_value("Books Print Settings", "logo", logo.file_url)

		make_logos_public.execute()

		self.assertEqual(frappe.db.get_single_value("Books Print Settings", "logo"), logo.file_url)
		self.assertTrue(frappe.db.get_value("File", logo.name, "is_private"))
		self.assertTrue(frappe.db.get_value("File", attachment.name, "is_private"))

	def test_patch_leaves_a_logo_with_the_content_of_an_attachment_private(self):
		logo = make_file("png", is_private=1)
		attachment = make_file("png", is_private=1)
		attachment.db_set(
			{
				"content_hash": logo.content_hash,
				"attached_to_doctype": "Books Customer",
				"attached_to_name": self.party.name,
			}
		)
		frappe.db.set_single_value("Books Print Settings", "logo", logo.file_url)

		make_logos_public.execute()

		self.assertEqual(frappe.db.get_single_value("Books Print Settings", "logo"), logo.file_url)
		self.assertTrue(frappe.db.get_value("File", attachment.name, "is_private"))

	def test_patch_leaves_a_logo_without_a_content_hash_private(self):
		logo = make_file("png", is_private=1)
		logo.db_set("content_hash", "")
		frappe.db.set_single_value("Books Print Settings", "logo", logo.file_url)

		make_logos_public.execute()

		self.assertTrue(frappe.db.get_value("File", logo.name, "is_private"))

	def test_built_in_formats_escape_what_they_print(self):
		unit = make_uom("Parts &copy;")
		item = make_item(self.income.name, self.expense.name, uoms=[{"uom": unit, "conversion_factor": 1}])
		address = make_address(address_line1="12 MG Road", city="Mumbai")
		frappe.db.set_single_value("Books Print Settings", "address", address.name)
		row = {"item_code": item.name, "uom": unit, "qty": 1, "price_list_rate": 10}
		invoice = frappe.get_doc(
			{"doctype": "Books Sales Invoice", "customer": self.party.name, "items": [row]}
		)
		invoice.insert()

		html = get_print(invoice.doctype, invoice.name, print_format="Business - Sales Invoice")

		self.assertIn(unit.replace("&", "&amp;"), html)
		# The rendered address keeps its markup.
		self.assertIn(get_address_display(address.name), html)

	def test_print_logo_must_be_an_uploaded_public_image(self):
		for logo, error in (
			("/files/no-such-logo.png", True),
			(make_file("png", is_private=1).file_url, True),
			(make_file("txt").file_url, True),
			(make_remote_file("https://example.com/logo.png").file_url, True),
			(make_file("png", file_name="Logo").file_url.replace("Logo", "logo"), True),
			(make_file("png").file_url, False),
		):
			with self.subTest(logo=logo):
				settings = frappe.get_single("Books Print Settings").update({"logo": logo})
				if error:
					self.assertRaisesRegex(
						frappe.ValidationError, "must be an uploaded public image", settings.save
					)
				else:
					settings.save()

	def test_print_settings_leave_out_a_logo_saved_before_books_checked_it(self):
		logo = '/files/logo.png" onerror="alert(1)'
		frappe.db.set_single_value("Books Print Settings", {"logo": logo, "display_logo": 1})

		self.assertIsNone(get_print_settings()["logo"])

	def test_setup_leaves_out_a_logo_saved_before_books_checked_it(self):
		_update_print_settings(frappe._dict(logo="https://example.com/logo.png", company_name="Print Co"))

		settings = frappe.get_single("Books Print Settings")
		self.assertFalse(settings.logo)
		self.assertFalse(settings.display_logo)
		self.assertEqual(settings.company_name, "Print Co")

	def test_print_font_is_frappes_print_settings_font(self):
		frappe_options = frappe.get_meta("Print Settings").get_options("font")
		self.assertEqual(frappe.get_meta("Books Print Settings").get_options("font"), frappe_options)
		with self.change_settings("Print Settings", font="Verdana"):
			self.assertEqual(frappe.get_single("Books Print Settings").as_dict()["font"], "Verdana")
			# Templates that set their font from it get Frappe's font stack.
			self.assertEqual(get_print_settings()["font"], "Verdana, sans-serif")

	def test_built_in_formats_print_in_frappes_print_font(self):
		invoice = self.make_invoice()
		with self.change_settings("Print Settings", font="Verdana"):
			for print_format in frappe.get_all("Print Format", {"module": "Frappe Books"}, pluck="name"):
				with self.subTest(print_format=print_format):
					self.assertNotIn("print.font", frappe.db.get_value("Print Format", print_format, "html"))
			html = get_print(invoice.doctype, invoice.name, print_format="Business - Sales Invoice")

		self.assertIn("font-family: Verdana, sans-serif", html)

	def test_setting_the_print_font_sets_frappes(self):
		with self.change_settings("Print Settings", font="Arial"):
			set_font("Monospace")
			self.assertEqual(frappe.db.get_single_value("Print Settings", "font"), "Monospace")

			save_print_settings({"font": "Verdana"})
			self.assertEqual(frappe.db.get_single_value("Print Settings", "font"), "Monospace")

	def test_only_print_settings_editors_change_the_print_font(self):
		with self.change_settings("Print Settings", font="Arial"):
			with self.set_user(ensure_user(MANAGER, "Books Manager")):
				# The unchanged font goes with each settings save.
				set_font("Arial")
				self.assertRaises(frappe.PermissionError, set_font, "Verdana")
			with self.set_user(ensure_user(USER, "Books User")):
				self.assertRaises(frappe.PermissionError, set_font, "Arial")

			self.assertEqual(frappe.db.get_single_value("Print Settings", "font"), "Arial")

	def test_invoice_prints_the_amount_each_payment_allocates_to_it(self):
		invoice, other = self.make_invoice(), self.make_invoice()
		self.make_payment({invoice: 50}).cancel()
		payment = self.make_payment({invoice: 100, other: 98})

		totals = get_print_totals(invoice.reload())

		self.assertEqual(
			totals["payment_details"],
			[
				{
					"allocated_amount": 100,
					"paid_amount": 198,
					"mode_of_payment": "Cash",
					"outstanding_amount": 98,
				}
			],
		)
		self.assertEqual(payment.paid_amount, 198)

	def test_printed_balances_end_at_what_the_invoice_still_owes(self):
		invoice = self.make_invoice()
		self.make_payment({invoice: 50})
		self.make_payment({invoice: 100})

		details = get_print_totals(invoice.reload())["payment_details"]

		self.assertEqual([row["outstanding_amount"] for row in details], [148, 48])
		self.assertEqual(invoice.outstanding_amount, 48)

	def test_invoice_totals_and_amount_in_words(self):
		invoice = self.make_invoice()

		totals = get_print_totals(invoice)

		self.assertEqual(totals["sub_total"], 180)
		self.assertEqual(totals["grand_total_in_words"], money_in_words(198, invoice.currency))

	def test_payment_prints_every_invoice_tax(self):
		payment = self.make_payment({self.make_invoice(): 99})

		totals = get_print_totals(payment)

		self.assertEqual(totals["taxes"], [{"account": self.tax_account.name, "amount": 9}])
		self.assertEqual(totals["sub_total"], 90)
		self.assertEqual(totals["paid_amount_in_words"], money_in_words(99, company_currency()))

	def test_payment_prints_the_realised_tax_it_stored(self):
		paid_tax = make_account("Print Tax Paid", root_type="Liability", account_type="Tax")
		other_tax = make_account("Print Other Tax", root_type="Liability", account_type="Tax")
		tax = frappe.get_doc(
			{
				"doctype": "Books Item Tax Template",
				"title": unique_name("Print Cash Tax"),
				"taxes": [
					{"tax_type": self.tax_account.name, "tax_rate": 10, "payment_account": paid_tax.name},
					{"tax_type": other_tax.name, "tax_rate": 5},
				],
			}
		).insert()
		self.item.set("taxes", [{"item_tax_template": tax.name}])
		self.item.save()
		invoice = self.make_invoice()
		self.make_payment({invoice: Decimal("10.04")})
		# A fresh share of 18 * 10.04 / 207 rounds to 0.87; the second payment realised 0.88.
		payment = self.make_payment({invoice: Decimal("10.04")})

		totals = get_print_totals(payment)

		self.assertEqual([row.amount for row in payment.realised_taxes], [Decimal("0.88")])
		self.assertEqual(
			totals["taxes"],
			[
				{"account": self.tax_account.name, "amount": Decimal("0.88")},
				{"account": other_tax.name, "amount": Decimal("0.44")},
			],
		)
		self.assertEqual(totals["sub_total"], Decimal("8.72"))

	def test_payment_prints_the_tax_of_an_invoice_it_realised_no_tax_for(self):
		paid_tax = make_account("Print Tax Paid", root_type="Liability", account_type="Tax")
		accrual_invoice = self.make_invoice()
		tax = frappe.get_doc(
			{
				"doctype": "Books Item Tax Template",
				"title": unique_name("Print Cash Tax"),
				"taxes": [
					{"tax_type": self.tax_account.name, "tax_rate": 10, "payment_account": paid_tax.name}
				],
			}
		).insert()
		self.item.set("taxes", [{"item_tax_template": tax.name}])
		self.item.save()
		payment = self.make_payment({self.make_invoice(): 198, accrual_invoice: 198})

		totals = get_print_totals(payment)

		self.assertEqual([row.amount for row in payment.realised_taxes], [18])
		self.assertEqual(totals["taxes"], [{"account": self.tax_account.name, "amount": 36}])

	def test_preview_renders_unsaved_html_for_a_document(self):
		invoice = self.make_invoice()

		with self.set_user(ensure_user(SYSTEM_MANAGER, "System Manager")):
			preview = preview_print_format(
				invoice.doctype,
				invoice.name,
				"<p>{{ doc.name }} {{ doc.party }}</p>",
				"@page { size: 8cm 22cm; }",
			)

		self.assertIn(f"<p>{invoice.name} {self.party.name}</p>", preview["html"])
		self.assertIn("@page { size: 8cm 22cm; }", preview["style"])

	def test_only_print_format_writers_preview_templates(self):
		invoice = self.make_invoice()
		# Template Jinja reads any table, so a Books Manager must not run it.
		html = '<p>{{ frappe.db.sql("select name from tabUser") }}</p>'

		for user, role in ((USER, "Books User"), (MANAGER, "Books Manager")):
			with self.subTest(role=role), self.set_user(ensure_user(user, role)):
				self.assertRaises(
					frappe.PermissionError, preview_print_format, invoice.doctype, invoice.name, html
				)

	def test_preview_reports_the_template_error_line(self):
		invoice = self.make_invoice()

		self.assertRaisesRegex(
			frappe.ValidationError,
			"Line 2",
			preview_print_format,
			invoice.doctype,
			invoice.name,
			"<p>\n{% if doc.name %}</p>",
		)

	def test_print_hints_list_document_and_print_settings_fields(self):
		hints = get_print_hints("Books Sales Invoice")

		self.assertEqual(hints["doc"]["customer"], "Customer")
		self.assertEqual(hints["doc"]["items"][0]["price_list_rate"], "Rate")
		self.assertNotIn("items_section_break_7", hints["doc"])
		self.assertEqual(hints["print"]["company_name"], "Company Name")
		self.assertEqual(hints["print"]["gstin"], "GSTIN")

	def test_print_hints_are_for_desk_users_and_printed_doctypes(self):
		with self.set_user(ensure_user(WEBSITE_USER)):
			self.assertRaises(frappe.PermissionError, get_print_hints, "Country")
		with self.set_user(ensure_user(USER, "Books User")):
			self.assertRaisesRegex(frappe.ValidationError, "no print templates", get_print_hints, "Country")

	def test_print_hints_load_for_a_books_doctype_with_a_print_format(self):
		make_print_format("Books Item")
		with self.set_user(ensure_user(USER, "Books User")):
			self.assertEqual(get_print_hints("Books Item")["doc"]["item_name"], "Item Name")

	def test_books_defaults_show_and_set_the_doctype_default_print_format(self):
		print_format = make_print_format("Books Journal Entry")
		# Frappe stores no virtual single values since frappe#43435; the fields need none.
		frappe.db.delete("Singles", {"doctype": "Books Defaults", "field": ("in", list(PRINT_FORMAT_FIELDS))})

		with self.set_user(ensure_user(MANAGER, "Books Manager")):
			set_print_formats({"journal_entry_print_template": print_format})
			self.assertEqual(default_print_format("Books Journal Entry"), print_format)
			shown = frappe.get_single("Books Defaults").as_dict()
			self.assertEqual(shown.journal_entry_print_template, print_format)

			set_print_formats({"journal_entry_print_template": None})
			self.assertIsNone(default_print_format("Books Journal Entry"))

	def test_a_settings_save_keeps_the_default_print_formats_set_elsewhere(self):
		# Frappe before frappe#43435 stores virtual single values; this copy holds none.
		frappe.db.set_single_value("Books Defaults", "journal_entry_print_template", None)
		print_format = make_print_format("Books Journal Entry")
		set_default_print_format("Books Journal Entry", print_format)

		save_defaults({"sales_invoice_terms": "Net 30", "journal_entry_print_template": None})

		self.assertEqual(default_print_format("Books Journal Entry"), print_format)

	def test_only_settings_writers_set_print_formats_of_the_fields_shown(self):
		with self.set_user(ensure_user(USER, "Books User")):
			self.assertRaises(
				frappe.PermissionError, set_print_formats, {"journal_entry_print_template": None}
			)
		self.assertRaisesRegex(
			frappe.ValidationError,
			"no print format field sales_terms",
			set_print_formats,
			{"sales_terms": None},
		)

	def test_print_formats_must_be_for_the_doctype_they_print(self):
		message = "not a print format for Books Sales Invoice"
		self.assertRaisesRegex(
			frappe.ValidationError,
			message,
			set_print_formats,
			{"sales_invoice_print_template": "Business - Payment"},
		)
		self.assertRaisesRegex(
			frappe.ValidationError, message, save_defaults, {"pos_print_template": "Business - Payment"}
		)
		profile = frappe.get_doc(
			{
				"doctype": "Books POS Profile",
				"name": unique_name("Print Profile"),
				"warehouse": "Stores",
				"print_format": "Business - Payment",
			}
		)
		self.assertRaisesRegex(frappe.ValidationError, message, profile.insert)

	def make_invoice(self):
		invoice = make_invoice(
			"Books Sales Invoice",
			self.party.name,
			self.receivable.name,
			self.item.name,
			self.income.name,
			make_auto_payment=0,
		)
		return invoice.submit()

	def make_payment(self, allocations):
		payment = frappe.get_doc(
			{
				"doctype": "Books Payment Entry",
				"party_type": self.party.doctype,
				"party": self.party.name,
				"posting_date": nowdate(),
				"payment_type": "Receive",
				"paid_from": self.receivable.name,
				"paid_to": self.cash.name,
				"mode_of_payment": "Cash",
				"paid_amount": sum(allocations.values()),
				"references": [
					{
						"reference_doctype": invoice.doctype,
						"reference_name": invoice.name,
						"allocated_amount": amount,
					}
					for invoice, amount in allocations.items()
				],
			}
		).insert()
		return payment.submit()


def make_print_format(doctype):
	return (
		frappe.get_doc(
			{
				"doctype": "Print Format",
				"name": unique_name("Test Format"),
				"doc_type": doctype,
				"custom_format": 1,
				"html": "<p>{{ doc.name }}</p>",
			}
		)
		.insert()
		.name
	)


def save_print_settings(values):
	"""Save Books Print Settings as /books does: the loaded copy with the changed values."""
	settings = frappe.get_single("Books Print Settings")
	settings.update(values)
	settings.save()


def save_defaults(values):
	"""Save Books Defaults as /books does: the loaded copy with the changed values."""
	defaults = frappe.get_single("Books Defaults")
	defaults.update(values)
	defaults.save()


def make_file(extension, is_private=0, file_name="logo"):
	file_name = f"{unique_name(file_name)}.{extension}"
	# Frappe reuses a file of the same content, so each one has its own.
	return frappe.get_doc(
		{"doctype": "File", "file_name": file_name, "content": file_name.encode(), "is_private": is_private}
	).insert(ignore_permissions=True)


def make_remote_file(file_url):
	return frappe.get_doc({"doctype": "File", "file_url": file_url, "is_private": 0}).insert(
		ignore_permissions=True
	)
