"""Invoice calculations, validation, posting, and cancellation behavior."""

import frappe
from frappe import _
from frappe.desk.form import linked_with
from frappe.model.document import Document
from frappe.utils import getdate

from frappe_books.accounting import returns, settlement
from frappe_books.accounting.accounts import (
	default_party_account,
	item_account_root_types,
	validate_account,
	validate_item_usage,
	validate_party_role,
	validate_row_accounts,
)
from frappe_books.accounting.ledger import LedgerPosting, delete_entries, reverse_entries
from frappe_books.accounting.money import (
	as_decimal,
	company_currency,
	field_rounded,
	rounded,
	sum_decimal,
	validate_number_sizes,
)
from frappe_books.accounting.payment import default_payment_account, map_invoice_payment
from frappe_books.commerce import pricing
from frappe_books.commerce.pos import pos_customer
from frappe_books.currency import exchange_rate
from frappe_books.inventory import invoice_transfer
from frappe_books.inventory.availability import validate_sale_batch_stock
from frappe_books.inventory.stock import (
	validate_batches,
	validate_listed_serial_numbers,
	validate_serial_numbers_not_gone,
)
from frappe_books.inventory.units import populate_units
from frappe_books.permissions import check_preview_permission, reset_new_rows_above_permlevel
from frappe_books.preview import Edits, clear_followers
from frappe_books.regional import validate_hsn_codes
from frappe_books.series import SeriesNamingMixin
from frappe_books.settings import require_feature, require_features, set_default_terms
from frappe_books.status import StatusMixin

# Besides the party and the date, the fields that standard rates follow.
RATE_FIELDS = ("price_list", "currency", "exchange_rate")
# The details a row takes from its item.
ITEM_DETAILS = ("item_code", "description", "unit", "transfer_unit", "tax", "hsn_code", "account")
# A row's price, details and other quantities follow these edits; a rate per transfer unit gives the rate.
ROW_FOLLOWS = {
	"item": ("rate", *ITEM_DETAILS),
	"transfer_rate": ("rate",),
	"transfer_unit": ("rate", "quantity"),
	"quantity": ("qty", "transfer_quantity"),
	"qty": ("quantity",),
	"transfer_quantity": ("quantity",),
}


class InvoiceController(StatusMixin, SeriesNamingMixin, Document):
	"""Totals and validation shared by quotes and invoices.

	Each kind of invoice sets the attributes below, and overrides the hooks its own rules need.
	"""

	transaction_type: str
	# Purchases buy purchase items from suppliers on purchase price lists, and credit the party.
	is_purchase: bool
	# The party's ledger account type, or None for a quote, which posts nothing.
	party_account_type: str | None
	# The item field that holds a row's income or expense account.
	item_account_field: str
	# The row fields the server fills again after a row's edits.
	row_follows = ROW_FOLLOWS

	def before_insert(self):
		# Row accounts are the server's to fill for users who cannot write them.
		reset_new_rows_above_permlevel(self)

	def before_validate(self):
		set_default_terms(self)
		self.calculate()

	def calculate(self, drop_invalid_coupons=False):
		"""Fill defaults, apply pricing and set the totals, without writing anything."""
		returns.set_quantity_signs(self.items, bool(self.get("return_against")))
		self.set_prices(drop_invalid_coupons)
		calculate_invoice(self)

	def set_prices(self, drop_invalid_coupons=False):
		"""Fill the defaults, standard rates included; sales and quotes also apply pricing rules and coupons.

		A return keeps its original's prices.
		"""
		if self.is_purchase or self.get("return_against"):
			self.populate_defaults()
		else:
			pricing.price(self, drop_invalid_coupons)

	def populate_defaults(self):
		"""Fill the POS, party and row defaults."""
		_populate_pos_defaults(self)
		self.populate_party_defaults()
		self.populate_rows(self.get("items", []))

	def populate_party_defaults(self):
		"""Bill in the party's currency, or a return in its original's, to the party's ledger, and return
		the party's defaults."""
		party = _party_defaults(self)
		if not (self.get("return_against") and _populate_return_currency(self)):
			_populate_currency(self, party.currency)
		if party and self.party_account_type:
			self.account = self.get("account") or _party_account(self, party.default_account)
		return party

	def populate_rows(self, rows):
		"""Fill the rows' units, item details, accounts and standard rates."""
		populate_units(rows, *returns.original_rows(self))
		items = _item_details({row.item for row in rows if row.item})
		rates = self.row_rates() if items else {}
		for row in rows:
			if row.item in items:
				_populate_row(self, row, items[row.item], rates)

	def row_rates(self):
		"""The rates rows without one take: a return's are those its original sold at."""
		if self.get("return_against"):
			return returns.sold_rates(self)
		return pricing.standard_rates(self)

	def deduct_redemption(self, total):
		"""Return the total less what redeemed loyalty points pay; only sales redeem them."""
		return total

	def validate(self):
		validate_invoice(self)

	def posted_amount(self, row, discount_apart):
		"""What the row posts: its amount, net of its discount unless the discount posts on its own."""
		return as_decimal(row.amount if discount_apart else row.item_discounted_total)

	@property
	def total_discount(self):
		"""Item discounts, as a virtual field."""
		return sum_decimal(row_discount(self, row) for row in self.items)

	@frappe.whitelist()
	def preview(self, check_coupons: bool = False, changed: list[str] | None = None):
		"""Calculate what a save would store, without saving, for a new document or an edited draft.

		`changed` names the fields the user edited since the last preview; what follows from them is
		filled again. A POS sale's cart changes under its coupons, so its preview takes off the
		ones that no longer apply, unless `check_coupons` asks why one does not.
		"""
		check_preview_permission(self)
		self.set_number_series()
		set_default_terms(self)
		self.follow_edits(Edits(changed))
		self.calculate(drop_invalid_coupons=bool(self.get("is_pos")) and not check_coupons)

	def follow_edits(self, edits):
		"""Clear what follows from the edited fields, so that `calculate` fills it again.

		A new party gives its account, currency and exchange rate, and a new date its exchange rate. Rows
		take the rates of a new party, date, price list, currency or exchange rate, except on a return.
		A field the user also edited stays.
		"""
		edited = edits.fields
		clear_followers(self, edited, self.follows)
		if edited & {"party", "date", *RATE_FIELDS} and not self.get("return_against"):
			_clear_standard_rates(self.items)
		for row in self.items:
			self.follow_row_edits(row, edits.of(row))

	@property
	def follows(self):
		"""The fields the server fills from the party and the date; a quote has no party account."""
		party_fields = ("currency", "exchange_rate", "account" if self.party_account_type else None)
		return {"party": tuple(filter(None, party_fields)), "date": ("exchange_rate",)}

	def follow_row_edits(self, row, edited):
		"""Fill again what follows a row's edits.

		A typed rate is the row's own; a new item or unit takes the standard rate again. Qty is the
		transfer quantity as the item table shows it. A typed discount amount discounts by amount, and a
		typed percentage by percentage.
		"""
		clear_followers(row, edited, self.row_follows)
		if edited & {"rate", "transfer_rate"}:
			row.is_manual_rate = 1
		elif edited & {"item", "transfer_unit"}:
			row.is_manual_rate = 0
		if "qty" in edited:
			row.transfer_quantity = row.qty
		if "set_item_discount_amount" not in edited:
			_follow_discount_edit(row, edited)
		if edited & {"item_discount_amount", "item_discount_percent"} and pricing.is_rule_priced(
			row, "discount"
		):
			# The typed discount replaced the rule's, so undoing the rule must not clear it.
			row.pricing_rule = None


INVOICE_DOCTYPES = ("Books Sales Invoice", "Books Purchase Invoice")
INVOICE_FEATURES = {
	"return_against": "enable_invoice_returns",
	"coupons": "enable_coupon_code",
	"is_pos": "enable_point_of_sale",
}


class PostingInvoiceController(InvoiceController):
	"""Ledger, outstanding and follow-up effects of submitting an invoice."""

	follow_up_fields = ("make_auto_payment", "make_auto_stock_transfer")

	def __setup__(self):
		# Frappe sets missing checks to 0 before any hook; `calculate` defaults these from the settings.
		self.dont_update_if_missing.extend(self.follow_up_fields)

	def before_validate(self):
		# Its submitted returns mark an invoice returned, and an unsubmitted one has none.
		self.is_returned = self.is_fully_returned = 0
		super().before_validate()

	def calculate(self, drop_invalid_coupons=False):
		super().calculate(drop_invalid_coupons)
		self.set_follow_up_defaults()

	def fill_mapped_values(self):
		"""Fill a mapped invoice as a save would, letting it choose its own follow-ups.

		frappe.new_doc sets every check box to 0, so the follow-up checks are cleared first.
		"""
		for fieldname in self.follow_up_fields:
			self.set(fieldname, None)
		self.calculate()

	def set_follow_up_defaults(self):
		"""Pay and transfer stock on submit when Books Defaults says where to, unless the caller chose."""
		if self.get("make_auto_payment") is None:
			self.make_auto_payment = int(bool(default_payment_account(self.doctype)))
		if self.get("make_auto_stock_transfer") is None:
			inventory = frappe.db.get_single_value("Books Accounting Settings", "enable_inventory")
			self.make_auto_stock_transfer = int(bool(inventory and invoice_transfer.default_location(self)))

	def validate(self):
		super().validate()
		self.create_batches()
		validate_batches([{"item": row.item, "batch": row.batch} for row in self.items])
		validate_sale_batch_stock(self)
		self.validate_serial_numbers()

	def validate_serial_numbers(self):
		"""Check the rows' serial numbers as a transfer would; a sale cannot list ones that already left stock.

		Serial numbers not yet received pass: a sale may be invoiced before its stock arrives.
		"""
		validate_listed_serial_numbers(self.items)
		if self.transaction_type == "sales" and not self.return_against and not self.back_reference:
			validate_serial_numbers_not_gone(self.items)

	def create_batches(self):
		"""Create the batches the rows need before they are checked; purchases create series batches."""

	def get_ledger_posting(self):
		"""Return the invoice's ledger entries, not yet posted."""
		posting = InvoicePosting(self)
		posting.on_party_side(self.account, self.grand_total, self.party)
		# Rows post net of their discounts, as in ERPNext; only a discount after tax posts on its own.
		discount_apart = self.posts_discount_apart()
		for row in self.items:
			posting.on_item_side(row.account, self.posted_amount(row, discount_apart))
		for tax in self.taxes:
			posting.on_item_side(tax.account, tax.amount)
		if discount_apart and self.total_discount:
			posting.on_party_side(_discount_account(), self.total_discount)
		return posting

	def posts_discount_apart(self):
		"""Whether the discounts post on their own, not off the rows: after tax, and as every discount did before
		rows posted net. A posted invoice keeps how it posted, a return posts as its original did, and an invoice
		as the stock it bills was valued, so each pair of documents clears."""
		if self.discount_after_tax:
			return True
		account = frappe.db.get_single_value("Books Accounting Settings", "discount_account")
		if posted := _ledger_accounts(self.doctype, self.name):
			return account in posted
		if self.return_against:
			return account in _ledger_accounts(self.doctype, self.return_against)
		return invoice_transfer.valued_gross(self)

	def before_submit(self):
		invoice_transfer.validate_invoice(self)
		settlement.open_balance(self)

	def on_submit(self):
		posting = self.get_ledger_posting()
		# A zero-value invoice posts nothing, as in ERPNext; its stock still moves.
		if not posting.is_empty():
			posting.post()
		settlement.refresh_party(self.party)
		invoice_transfer.on_invoice_submit(self)
		if self.return_against:
			returns.update_return_status(self, include_current=True)
		# POS invoices are paid at the counter with the tendered payment method.
		if self.make_auto_payment and self.outstanding_amount and not self.get("is_pos"):
			self.pay_outstanding_amount()

	def pay_outstanding_amount(self):
		# The submit makes the payment, so it needs no right to make payments.
		payment = map_invoice_payment(self.doctype, self.name, ignore_permissions=True)
		payment.flags.ignore_permissions = True
		# No one enters a bank reference or clearance for an automatic payment: it refers to
		# the invoice and clears as it is made.
		payment.reference_id = self.name
		payment.clearance_date = getdate(payment.date)
		payment.insert()
		payment.submit()
		settlement.reload_balance(self)

	@frappe.whitelist()
	def cancel_with_linked_docs(self, linked_docs: list[dict]):
		"""Cancel `linked_docs`, the payments `get_payments_to_cancel` listed, and then the invoice.

		Both happen in one transaction. The payments change the invoice, so it is reloaded first.
		"""
		linked_with.cancel_all_linked_docs(frappe.as_json(linked_docs))
		self.reload()
		self.cancel()

	def before_cancel(self):
		returns.validate_no_submitted_returns(self.doctype, self.name, for_update=True)
		invoice_transfer.before_invoice_cancel(self)
		settlement.clear_balance(self)

	def on_cancel(self):
		reverse_entries(self)
		settlement.refresh_party(self.party)
		invoice_transfer.on_invoice_cancel(self)
		if self.return_against:
			returns.update_return_status(self, include_current=False)

	def on_trash(self):
		delete_entries(self)
		self.delete_cancelled_follow_ups()

	def delete_cancelled_follow_ups(self):
		"""Delete the cancelled stock transfers and payments made for this invoice, with the user's rights."""
		invoice_transfer.delete_cancelled_transfers(self)
		payments = frappe.get_all(
			"Books Payment For",
			filters={"reference_type": self.doctype, "reference_name": self.name, "docstatus": 2},
			pluck="parent",
		)
		for name in set(payments):
			frappe.delete_doc("Books Payment", name)


class InvoiceItemController(Document):
	"""A quote or invoice row, priced per stock unit."""

	@property
	def transfer_rate(self):
		"""The rate per transfer unit, as a virtual field, to show next to the transfer quantity."""
		currency = getattr(getattr(self, "parent_doc", None), "currency", None)
		return rounded(as_decimal(self.rate) * as_decimal(self.unit_conversion_factor or 1), currency)


@frappe.whitelist()
def get_payments_to_cancel(doctype: str, name: str) -> list[dict]:
	"""Return the submitted payments of an invoice, which cancelling it also cancels.

	A submitted return blocks the cancellation, so it is reported before the user confirms.
	"""
	if doctype not in INVOICE_DOCTYPES:
		frappe.throw(_("Only invoices list the payments their cancellation cancels."))
	frappe.has_permission(doctype, "cancel", doc=name, throw=True)
	returns.validate_no_submitted_returns(doctype, name)
	payments = frappe.get_all(
		"Books Payment For",
		filters={"reference_type": doctype, "reference_name": name, "docstatus": 1},
		pluck="parent",
		distinct=True,
	)
	return [{"doctype": "Books Payment", "name": payment, "docstatus": 1} for payment in payments]


def calculate_invoice(invoice):
	original = invoice.get("return_against") and frappe.get_doc(invoice.doctype, invoice.return_against)
	if original:
		returns.share_fixed_row_discounts(invoice, original)
	taxes = {}
	for row in invoice.items:
		_calculate_row(invoice, row, taxes)
	invoice.set("taxes", list(taxes.values()))
	_calculate_totals(invoice)


def _calculate_row(invoice, row, taxes):
	"""The rate rounds to its field's precision, finer than the currency, as a rate per stock unit can
	be less than its smallest unit; the amount rounds to the currency."""
	currency = invoice.get("currency")
	if row.rate:
		row.rate = field_rounded(row, "rate", row.rate)
	row.amount = rounded(as_decimal(row.rate) * as_decimal(row.quantity), currency)
	discount = _item_discount(row, row.amount, currency)
	tax_base = row.amount if invoice.discount_after_tax else row.amount - discount
	row_tax = _add_row_taxes(row, tax_base, taxes, currency)
	if invoice.discount_after_tax:
		row.item_taxed_total = row.amount + row_tax
		row.item_discounted_total = row.item_taxed_total - _item_discount(row, row.item_taxed_total, currency)
	else:
		row.item_discounted_total = row.amount - discount
		row.item_taxed_total = row.item_discounted_total + row_tax


def _add_row_taxes(row, base, taxes, currency):
	row_tax = as_decimal(0)
	for detail in _tax_details(row.tax):
		amount = rounded(base * as_decimal(detail.rate) / 100, currency)
		tax = taxes.setdefault(
			detail.account, {"account": detail.account, "rate": detail.rate, "amount": as_decimal(0)}
		)
		if as_decimal(tax["rate"]) != as_decimal(detail.rate):
			# The items tax the account at different rates, so the row has no one rate.
			tax["rate"] = 0
		tax["amount"] += amount
		row_tax += amount
	return row_tax


def _calculate_totals(invoice):
	currency = invoice.get("currency")
	invoice.net_total = sum_decimal(row.amount for row in invoice.items)
	grand_total = invoice.deduct_redemption(
		invoice.net_total + sum_decimal(tax.amount for tax in invoice.taxes) - invoice.total_discount
	)
	invoice.grand_total = rounded(grand_total, currency)
	invoice.base_grand_total = rounded(invoice.grand_total * as_decimal(invoice.exchange_rate or 1))
	if invoice.docstatus == 0:
		settlement.open_balance(invoice)


def row_discount(invoice, row):
	"""Return the item discount of a calculated row, signed like its amount."""
	undiscounted = row.item_taxed_total if invoice.discount_after_tax else row.amount
	return as_decimal(undiscounted) - as_decimal(row.item_discounted_total)


def validate_invoice(invoice):
	if not invoice.items:
		frappe.throw(_("At least one invoice item is required."))
	returns.validate_quantity_signs(invoice)
	_validate_features(invoice)
	_validate_party_and_account(invoice)
	pricing.validate_price_list(invoice)
	if as_decimal(invoice.exchange_rate) <= 0:
		frappe.throw(
			_("Set an exchange rate from {0} to {1} above zero.").format(invoice.currency, company_currency())
		)
	for row in invoice.items:
		_validate_row(invoice, row)
	_validate_row_accounts(invoice)
	_validate_total_sign(invoice)
	validate_number_sizes(invoice)
	validate_hsn_codes(invoice.items)
	validate_item_usage(invoice, invoice.is_purchase)
	if invoice.get("return_against"):
		returns.validate_return(invoice)


def _validate_total_sign(invoice):
	"""Negative taxes cannot take a sale below zero, nor taxes a return above it."""
	total = as_decimal(invoice.grand_total)
	if invoice.get("return_against"):
		if total > 0:
			frappe.throw(_("Taxes cannot make a return's grand total positive."))
	elif total < 0:
		frappe.throw(_("Negative taxes cannot make the grand total negative."))


def _validate_features(invoice):
	"""Reject what the Books app offers only while its feature is on."""
	require_features(invoice, INVOICE_FEATURES)
	if invoice.get("reference_type") == "Books Lead":
		require_feature("enable_lead")
	if _has_manual_discount(invoice):
		require_feature("enable_discounting")


def _has_manual_discount(invoice):
	"""Pricing rules discount rows under their own switch; other row discounts need discounting."""
	return any(
		as_decimal(row.item_discount_percent) or as_decimal(row.item_discount_amount)
		for row in invoice.items
		if not row.get("pricing_rule")
	)


def _validate_party_and_account(invoice):
	"""Sales go to customers and receivables, purchases to suppliers and payables."""
	if _has_books_party(invoice):
		validate_party_role(invoice, invoice.is_purchase)
	if invoice.party_account_type:
		validate_account(invoice, "account", (invoice.party_account_type,))


def _validate_row_accounts(invoice):
	"""Rows post to the kinds of ledger their items' defaults may hold."""
	tracked = set(
		frappe.get_all(
			"Books Item",
			filters={"name": ["in", list({row.item for row in invoice.items})], "track_item": 1},
			pluck="name",
		)
	)
	for track_item in (True, False):
		rows = [row for row in invoice.items if (row.item in tracked) == track_item]
		root_types = item_account_root_types(invoice.item_account_field, track_item)
		validate_row_accounts(rows, "account", root_types=root_types)


def _validate_row(invoice, row):
	if not row.item:
		frappe.throw(_("Every invoice row requires an item."))
	quantity = as_decimal(row.quantity)
	if quantity == 0:
		frappe.throw(_("Item quantity cannot be zero."))
	if as_decimal(row.rate) < 0:
		frappe.throw(_("Item rate cannot be negative."))
	_validate_row_discount(row)


def _validate_row_discount(row):
	if row.set_item_discount_amount:
		if not 0 <= as_decimal(row.item_discount_amount) <= abs(as_decimal(row.amount)):
			frappe.throw(_("Item discount amount cannot exceed the row amount."))
	elif not 0 <= as_decimal(row.item_discount_percent) <= 100:
		frappe.throw(_("Item discount percent must be between 0 and 100."))


class InvoicePosting(LedgerPosting):
	"""An invoice's ledger entries, in base currency, on the party's side or the items' side.

	Sales debit the party and purchases credit it; a return's negative amounts reverse its invoice.
	"""

	def __init__(self, invoice):
		super().__init__(invoice)
		self.exchange_rate = as_decimal(invoice.exchange_rate or 1)
		self.is_party_credited = invoice.is_purchase

	def on_party_side(self, account, amount, party=None):
		"""Post an invoice-currency amount on the party's side, as the discount is."""
		self.add_entry(account, amount, party, credit=self.is_party_credited)

	def on_item_side(self, account, amount):
		"""Post an invoice-currency amount on the side of the items and taxes."""
		self.add_entry(account, amount, None, credit=not self.is_party_credited)

	def add_entry(self, account, amount, party, credit):
		"""A negative amount, like a return's or a negative tax, posts on the other side."""
		base_amount = as_decimal(amount) * self.exchange_rate
		is_credit = credit if base_amount >= 0 else not credit
		(self.credit if is_credit else self.debit)(account, abs(base_amount), party)


def _ledger_accounts(doctype, name):
	"""The accounts a submitted invoice posted to."""
	filters = {"voucher_type": doctype, "voucher_no": name}
	return set(frappe.get_all("Books Ledger Entry", filters=filters, pluck="account"))


def _discount_account():
	account = frappe.db.get_single_value("Books Accounting Settings", "discount_account")
	if not account:
		frappe.throw(_("Set a discount account in Books Accounting Settings."))
	return account


def _populate_pos_defaults(invoice):
	"""A POS sale bills the POS customer to the POS Settings account, unless told otherwise."""
	if not invoice.get("is_pos"):
		return
	invoice.party = invoice.party or pos_customer()
	invoice.account = invoice.get("account") or frappe.db.get_single_value(
		"Books Pos Settings", "default_account"
	)


def _party_account(invoice, account):
	"""The party's ledger if it suits the invoice, else the company's default, else the newest that does.

	A party with both roles has one ledger, receivable or payable, for either invoice.
	"""
	account_type = invoice.party_account_type
	if account and frappe.db.get_value("Books Account", account, "account_type") == account_type:
		return account
	return default_party_account(account_type)


def _party_defaults(invoice):
	"""Return the party's invoice defaults; a quote to a lead has none."""
	if not invoice.party or not _has_books_party(invoice):
		return frappe._dict()
	fields = ["currency", "default_account", "loyalty_program"]
	return frappe.db.get_value("Books Party", invoice.party, fields, as_dict=True) or frappe._dict()


def _has_books_party(invoice):
	"""Quotes can go to a lead instead."""
	return (invoice.get("reference_type") or "Books Party") == "Books Party"


def _populate_currency(invoice, party_currency):
	"""Bill in the party's currency at an exchange rate rounded to its field; the company currency needs
	no exchange rate.

	A saved draft that a new party moves to another currency takes that currency's exchange rate and
	standard rates.
	"""
	company = company_currency()
	invoice.currency = party_currency or company
	saved = invoice.get_doc_before_save()
	if saved and saved.currency != invoice.currency:
		invoice.exchange_rate = None
		if not invoice.get("return_against"):
			_clear_standard_rates(invoice.get("items", []))
	if invoice.currency == company:
		invoice.exchange_rate = 1
	elif not invoice.get("exchange_rate"):
		invoice.exchange_rate = exchange_rate(invoice.currency, company, invoice.date)
	if invoice.exchange_rate:
		invoice.exchange_rate = field_rounded(invoice, "exchange_rate", invoice.exchange_rate)


def _follow_discount_edit(row, edited):
	if "item_discount_amount" in edited:
		row.set_item_discount_amount = 1
	elif "item_discount_percent" in edited:
		row.set_item_discount_amount = 0


def _clear_standard_rates(rows):
	"""Let rows take the standard rate again, except free rows and rates the user set."""
	for row in rows:
		if not (row.is_manual_rate or row.get("is_free_item")):
			row.rate = None


def _populate_return_currency(invoice):
	"""A return credits in its original's currency at its exchange rate, as ERPNext requires; only the
	original's readers see them. Return whether the original exists; the save refuses a missing one."""
	original = frappe.db.get_value(
		invoice.doctype, invoice.return_against, ["currency", "exchange_rate"], as_dict=True
	)
	if not original:
		return False
	frappe.has_permission(invoice.doctype, "read", doc=invoice.return_against, throw=True)
	invoice.currency, invoice.exchange_rate = original.currency, original.exchange_rate
	return True


def _populate_row(invoice, row, item, rates):
	for fieldname in ("item_code", "description", "unit", "hsn_code"):
		if not row.get(fieldname):
			row.set(fieldname, item.get(fieldname))
	# A tax left out follows the item; an empty one sent, as a cleared tax, stays empty.
	if row.get("tax") is None:
		row.tax = item.tax
	_populate_rate_from_transfer_rate(row)
	if not row.rate and not (row.is_manual_rate or row.get("is_free_item")):
		row.rate = _row_rate(invoice, row, rates)
	if not row.account:
		row.account = item.get(invoice.item_account_field)
	# The Qty column shows the quantity in the transfer unit.
	row.qty = row.transfer_quantity


def _row_rate(invoice, row, rates):
	"""A sold rate is already per stock unit in the invoice currency; a standard rate is converted."""
	if invoice.get("return_against"):
		return rates.get(row.item)
	return pricing.standard_rate(invoice, row, rates)


def _populate_rate_from_transfer_rate(row):
	"""Take a manual rate sent only per transfer unit, as /books sends an edited one, per stock unit.

	A sent rate wins over the virtual `transfer_rate`, which `row.get` reads as sent.
	"""
	transfer_rate = row.get("transfer_rate")
	if row.is_manual_rate and row.get("rate") is None and transfer_rate is not None:
		row.rate = as_decimal(transfer_rate) / as_decimal(row.unit_conversion_factor or 1)


def _item_details(names):
	if not names:
		return {}
	rows = frappe.get_all(
		"Books Item",
		filters={"name": ["in", sorted(names)]},
		fields=[
			"name",
			"item_code",
			"description",
			"unit",
			"tax",
			"item_group.tax as group_tax",
			"hsn_code",
			"income_account",
			"expense_account",
		],
	)
	for row in rows:
		row.tax = row.tax or row.group_tax
	return {row.name: row for row in rows}


def _tax_details(tax_name):
	if not tax_name:
		return []
	return frappe.get_cached_doc("Books Tax", tax_name).details


def _item_discount(row, amount, currency):
	if row.set_item_discount_amount:
		discount = as_decimal(row.item_discount_amount)
	else:
		discount = abs(amount) * as_decimal(row.item_discount_percent) / 100
	return rounded(-discount if amount < 0 else discount, currency)
