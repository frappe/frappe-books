"""Payment validation, posting, and allocation behavior."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc

from frappe_books.accounting import settlement
from frappe_books.accounting.accounts import (
	default_party_account,
	latest_ledger_account,
	validate_party_account,
	validate_payment_account,
)
from frappe_books.accounting.ledger import LedgerPosting, delete_entries, reverse_entries
from frappe_books.accounting.money import as_decimal, rounded, sum_decimal, validate_number_sizes
from frappe_books.commerce.pos import counter_cash_account, open_shift_name, takes_counter_cash
from frappe_books.permissions import check_preview_permission
from frappe_books.preview import Edits, clear_followers, clear_row_followers
from frappe_books.series import SeriesNamingMixin
from frappe_books.status import StatusMixin

REFERENCE_DOCTYPES = {
	"SalesInvoice": "Books Sales Invoice",
	"PurchaseInvoice": "Books Purchase Invoice",
	"Books Sales Invoice": "Books Sales Invoice",
	"Books Purchase Invoice": "Books Purchase Invoice",
}
# A reference takes its invoice's amount again when its invoice changes.
REFERENCE_FOLLOWS = dict.fromkeys(("reference_type", "reference_name"), ("amount",))


class PaymentController(StatusMixin, SeriesNamingMixin, Document):
	def before_validate(self):
		for row in self.payment_references:
			row.reference_type = REFERENCE_DOCTYPES.get(row.reference_type, row.reference_type)
		self.round_amounts()
		self.set_missing_values()

	@frappe.whitelist()
	def preview(self, changed: list[str] | None = None):
		"""Fill the values a save would fill, without saving, for the form to show them.

		`changed` names the fields the user edited since the last preview; what follows from them is
		filled again.
		"""
		check_preview_permission(self)
		self.set_number_series()
		edits = Edits(changed)
		clear_followers(self, edits.fields, self.follows)
		clear_row_followers(self, edits, "payment_references", REFERENCE_FOLLOWS)
		self.round_amounts()
		self.set_missing_values()
		# The fills show what the invoices hold, which only their readers may see.
		for row in self.payment_references:
			if row.reference_name:
				frappe.has_permission(row.reference_type, "read", doc=row.reference_name, throw=True)
		self.settle_only_reference()

	@property
	def follows(self):
		"""What the server fills again: accounts after the party, type or method, and the amount after the references.

		The references also give the type and the party's ledger, unless no invoice does.
		"""
		has_invoice = bool(self.payment_references and self.payment_references[0].reference_name)
		return {
			"party": ("payment_type", "account"),
			"payment_type": ("account", "payment_account"),
			"payment_method": ("payment_account",),
			"payment_references": ("amount", "payment_type", "account") if has_invoice else ("amount",),
		}

	def round_amounts(self):
		"""Round the typed amounts to the currency, so the invoices settle by what the ledger posts."""
		self.amount = rounded(self.amount)
		self.writeoff = rounded(self.writeoff)
		for row in self.payment_references:
			row.amount = rounded(row.amount)

	def settle_only_reference(self):
		"""In the form, a payment's only reference settles all of it, up to what its invoice owes, as a save
		allocates it; the rest stays unallocated, as in ERPNext."""
		if len(self.payment_references) != 1 or not self.amount:
			return
		row = self.payment_references[0]
		amount = as_decimal(self.amount)
		row.amount = min(amount, _outstanding(row, self.payment_type)) if row.reference_name else amount

	def set_missing_values(self):
		"""Fill the party, payment type, accounts and amounts the way the Books app does while editing."""
		party = self.get_party()
		self.set_reference_types(party)
		invoice = self.get_first_invoice()
		if not party and invoice:
			self.party = invoice.party
			party = self.get_party()
		self.payment_type = self.payment_type or _default_payment_type(party, invoice)
		self.reference_type = _reference_type(invoice, self.payment_type) or self.reference_type
		self.account = self.account or _default_party_account(party, invoice, self.payment_type)
		self.payment_account = self.payment_account or method_payment_account(
			self.payment_method, invoice, self.owner
		)
		self.set_amounts()

	def get_party(self):
		fields = ["role", "default_account"]
		return self.party and frappe.db.get_value("Books Party", self.party, fields, as_dict=True)

	def set_reference_types(self, party):
		"""A reference without a type is a supplier's purchase invoice, else a sales invoice."""
		is_supplier = party and party.role == "Supplier"
		doctype = "Books Purchase Invoice" if is_supplier else "Books Sales Invoice"
		for row in self.payment_references:
			row.reference_type = row.reference_type or doctype

	def set_amounts(self):
		"""Allocate each invoice what it owes, and settle what is allocated unless an amount is set."""
		for row in self.payment_references:
			row.amount = row.amount or _outstanding(row, self.payment_type)
		self.amount = self.amount or sum_decimal(row.amount for row in self.payment_references)
		self.amount_paid = rounded(as_decimal(self.amount) - as_decimal(self.writeoff))

	def get_first_invoice(self):
		"""Return the doctype, party, return link, account and POS flag of the first referenced invoice."""
		row = self.payment_references[0] if self.payment_references else None
		if not row or row.reference_type not in REFERENCE_DOCTYPES.values():
			return None
		fields = ["party", "return_against", "account"]
		if row.reference_type == "Books Sales Invoice":
			fields.append("is_pos")
		invoice = frappe.db.get_value(row.reference_type, row.reference_name, fields, as_dict=True)
		return invoice and frappe._dict(invoice, doctype=row.reference_type)

	def validate(self):
		validate_number_sizes(self)
		if as_decimal(self.amount) <= 0:
			frappe.throw(_("Payment amount must be greater than zero."))
		if as_decimal(self.writeoff) < 0 or as_decimal(self.writeoff) > as_decimal(self.amount):
			frappe.throw(_("Write-off must be between zero and the payment amount."))
		if self.account == self.payment_account:
			frappe.throw(_("The From and To accounts cannot be the same."))
		self.validate_accounts()
		self.validate_payment_method()
		allocations = _validate_allocations(self)
		self.validate_counter_account([invoice for invoice, _amount in allocations])
		self.set("taxes", _realised_taxes(allocations))

	def validate_accounts(self):
		"""The account is the party's ledger; the payment account suits the payment method."""
		validate_party_account(self, "account", frappe.db.get_value("Books Party", self.party, "role"))
		method_type = self.payment_method and frappe.get_cached_value(
			"Books Payment Method", self.payment_method, "type"
		)
		validate_payment_account(self, "payment_account", method_type)

	def validate_payment_method(self):
		validate_payment_details(self.payment_method, self.reference_id, self.clearance_date)

	def validate_counter_account(self, invoices):
		"""The counter takes the cash for POS invoices paid during the payer's open shift, and only that."""
		if takes_counter_cash(invoices, self.payment_method, self.owner):
			counter = counter_cash_account()
			if self.payment_account != counter:
				frappe.throw(
					_("Cash payments for POS invoices must use the counter cash account {0}.").format(counter)
				)
		elif _is_counter_only(self.payment_account, self.payment_method):
			frappe.throw(
				_(
					"Only cash for POS invoices, paid during your open POS shift, goes to the counter cash account {0}."
				).format(self.payment_account)
			)

	def on_submit(self):
		posting = LedgerPosting(self)
		if self.payment_type == "Receive":
			posting.debit(self.payment_account, self.amount_paid, self.party)
			posting.credit(self.account, self.amount, self.party)
		else:
			posting.debit(self.account, self.amount, self.party)
			posting.credit(self.payment_account, self.amount_paid, self.party)
		_post_taxes(self, posting)
		_post_writeoff(self, posting)
		posting.post()
		self.settle_references(reverse=False)

	def on_cancel(self):
		reverse_entries(self)
		self.settle_references(reverse=True)

	def settle_references(self, reverse):
		"""Settle each referenced invoice by its allocation, or take it back, and the party's total."""
		for row in self.payment_references:
			invoice = frappe.get_doc(row.reference_type, row.reference_name, for_update=True)
			settlement.settle(invoice, abs(as_decimal(row.amount)), reverse)
		settlement.refresh_party(self.party)

	def on_trash(self):
		delete_entries(self)


def _outstanding(row, payment_type):
	"""What the referenced invoice still owes; negative for one the payment nets off."""
	if not row.reference_name or row.reference_type not in REFERENCE_DOCTYPES.values():
		return 0
	fields = ["outstanding_amount", "return_against"]
	invoice = frappe.db.get_value(row.reference_type, row.reference_name, fields, as_dict=True)
	if not invoice:
		return 0
	return reference_sign(payment_type, row.reference_type, invoice.return_against) * settlement.due(invoice)


def _default_payment_type(party, invoice):
	if invoice:
		return payment_type_for(invoice.doctype, bool(invoice.return_against))
	if party:
		return "Pay" if party.role == "Supplier" else "Receive"
	return None


def _reference_type(invoice, payment_type):
	"""The list a payment shows in: its invoice's, else Purchase Payments for Pay and Sales Payments for Receive."""
	if invoice:
		return "PurchaseInvoice" if invoice.doctype == "Books Purchase Invoice" else "SalesInvoice"
	if payment_type:
		return "PurchaseInvoice" if payment_type == "Pay" else "SalesInvoice"
	return None


def _default_party_account(party, invoice, payment_type):
	"""The invoice's ledger, else the party's, else the company's default payable or receivable ledger."""
	if invoice:
		return invoice.account
	if party and party.role != "Both" and party.default_account:
		return party.default_account
	return default_party_account("Payable" if payment_type == "Pay" else "Receivable")


def method_payment_account(payment_method, invoice=None, payer=None):
	"""POS cash goes to the counter during the payer's open shift, other payments to the method's account, else
	the newest ledger of the method's kind."""
	fields = ["type", "account"]
	method = payment_method and frappe.db.get_value(
		"Books Payment Method", payment_method, fields, as_dict=True
	)
	if not method:
		return None
	if invoice and takes_counter_cash([invoice], payment_method, payer):
		return counter_cash_account()
	if method.account:
		return method.account
	return latest_ledger_account("Cash" if method.type == "Cash" else "Bank")


def _is_counter_only(account, payment_method):
	"""Whether the account is the POS counter and not also the method's own account, which a counter can be."""
	counter = frappe.db.get_single_value("Books Pos Settings", "cash_account")
	own = payment_method and frappe.get_cached_value("Books Payment Method", payment_method, "account")
	return bool(counter) and account == counter and account != own


def _validate_allocations(payment):
	"""Lock and check each referenced invoice by its row, as each invoice has one row."""
	allocations = []
	references = set()
	for row in payment.payment_references:
		key = (row.reference_type, row.reference_name)
		if key in references:
			frappe.throw(_("Row #{0}: Duplicate entry in References {1} {2}").format(row.idx, *key))
		references.add(key)
		amount = as_decimal(row.amount)
		if not amount:
			frappe.throw(_("Allocated amounts must be greater than zero."))
		invoice = _referenced_invoice(payment, *key)
		_validate_allocation(payment, invoice, amount)
		allocations.append((invoice, amount))
	total = sum_decimal(amount for _invoice, amount in allocations)
	if total > as_decimal(payment.amount):
		frappe.throw(_("Payment allocations cannot exceed the settled amount, including the write-off."))
	if allocations and total <= 0:
		frappe.throw(_("Payment allocations must add up to more than zero."))
	return allocations


def _validate_allocation(payment, invoice, amount):
	"""An invoice of the payment's type takes a positive amount, and one the payment nets off, like a
	sale's credit note in a receipt, a negative one, as in ERPNext."""
	payment_type = payment_type_for(invoice.doctype, bool(invoice.return_against))
	if payment.payment_type != payment_type and amount > 0:
		frappe.throw(_("A payment for {0} must be a {1} payment.").format(invoice.name, payment_type))
	if payment.payment_type == payment_type and amount < 0:
		frappe.throw(_("Allocated amounts must be greater than zero."))
	outstanding = settlement.due(invoice)
	if abs(amount) > outstanding:
		frappe.throw(_("Allocated amount exceeds the invoice outstanding amount."))
	if abs(amount) < outstanding and not frappe.db.get_single_value(
		"Books Accounting Settings", "enable_partial_payment"
	):
		frappe.throw(
			_("Enable partial payments to pay less than the outstanding amount of {0}.").format(invoice.name)
		)
	_validate_party_account(payment, invoice)


def _validate_party_account(payment, invoice):
	"""A payment settles an invoice on the ledger the invoice posted to, as ERPNext checks."""
	if invoice.account != payment.account:
		frappe.throw(
			_("Invoice {0} is associated with {1}, but Party Account is {2}.").format(
				invoice.name, invoice.account, payment.account
			)
		)


def _referenced_invoice(payment, doctype, name):
	if doctype not in REFERENCE_DOCTYPES.values():
		frappe.throw(_("Select a sales or purchase invoice reference."))
	invoice = frappe.get_doc(doctype, name, for_update=True, check_permission="read")
	if invoice.docstatus != 1:
		frappe.throw(_("Submit invoice {0} before allocating a payment to it.").format(name))
	if invoice.party != payment.party:
		frappe.throw(_("Invoice {0} does not belong to party {1}.").format(name, payment.party))
	return invoice


def _realised_taxes(allocations):
	"""Move invoice taxes that have a payment account to it, in proportion to what is paid."""
	realised = _realised_so_far([invoice for invoice, _amount in allocations])
	taxes = []
	for invoice, amount in allocations:
		taxes += _invoice_realised_taxes(invoice, abs(amount), realised)
	return [tax for tax in taxes if tax["amount"]]


def _invoice_realised_taxes(invoice, amount, realised):
	"""Each tax account's share of what is paid after this payment, less what other payments realised,
	so the shares add up to the full tax however payments are cancelled."""
	payment_accounts = _tax_payment_accounts(invoice)
	total = abs(as_decimal(invoice.base_grand_total))
	if not payment_accounts or not total:
		return []
	paid = total - settlement.due(invoice) + amount
	taxes = {}
	for tax in invoice.taxes:
		if tax.account not in payment_accounts:
			continue
		key = (invoice.doctype, invoice.name, tax.account)
		row = taxes.setdefault(
			key,
			{
				"reference_doctype": invoice.doctype,
				"reference_name": invoice.name,
				"account": payment_accounts[tax.account],
				"from_account": tax.account,
				"rate": tax.rate,
				"amount": -realised[key],
			},
		)
		row["amount"] += tax_share(invoice, tax, paid)
	return list(taxes.values())


def _realised_so_far(invoices):
	"""The tax that submitted payments realised, by invoice and tax account, read with a locking read: an
	earlier read's snapshot can miss a payment that settled the locked invoice since."""
	realised = defaultdict(as_decimal)
	if not invoices:
		return realised
	rows = frappe.db.get_values(
		"Books Tax Summary",
		{
			"parenttype": "Books Payment",
			"docstatus": 1,
			"reference_name": ["in", [invoice.name for invoice in invoices]],
		},
		["reference_doctype", "reference_name", "from_account", "amount"],
		as_dict=True,
		for_update=True,
	)
	for row in rows:
		realised[row.reference_doctype, row.reference_name, row.from_account] += as_decimal(row.amount)
	return realised


def tax_share(invoice, tax, amount):
	"""Return the base-currency part of an invoice tax that `amount` settles; a negative tax, like a
	withholding, gives a negative part."""
	total = abs(as_decimal(invoice.base_grand_total))
	base_tax = settlement.signed(invoice, tax.amount) * as_decimal(invoice.exchange_rate or 1)
	return rounded(base_tax * amount / total)


def _tax_payment_accounts(invoice):
	"""Map each invoice tax account to the account its tax moves to on payment."""
	accounts = {}
	for tax_name in {row.tax for row in invoice.items if row.tax}:
		for detail in frappe.get_cached_doc("Books Tax", tax_name).details:
			if not detail.payment_account:
				continue
			if accounts.setdefault(detail.account, detail.payment_account) != detail.payment_account:
				frappe.throw(
					_("Tax account {0} moves to more than one payment account.").format(detail.account)
				)
	return accounts


def _post_taxes(payment, posting):
	"""Move each realised tax from its invoice account to its payment account, as a payment of its invoice's own
	type would; a negative one, like a withholding, moves the other way, as an invoice posts it."""
	netted = netted_references(payment)
	for tax in payment.taxes:
		is_netted = (tax.reference_doctype, tax.reference_name) in netted
		amount = as_decimal(tax.amount)
		if (payment.payment_type == "Receive") == is_netted:
			amount = -amount
		debit, credit = (tax.from_account, tax.account) if amount > 0 else (tax.account, tax.from_account)
		posting.debit(debit, abs(amount))
		posting.credit(credit, abs(amount))


def _post_writeoff(payment, posting):
	writeoff = as_decimal(payment.writeoff)
	if writeoff == 0:
		return
	writeoff_account = frappe.db.get_single_value("Books Accounting Settings", "write_off_account")
	if not writeoff_account:
		frappe.throw(_("Set a write-off account in Books Accounting Settings."))
	if payment.payment_type == "Pay":
		posting.credit(writeoff_account, writeoff)
	else:
		posting.debit(writeoff_account, writeoff)


def payment_type_for(invoice_doctype, is_return):
	"""Money comes in for sales and for purchase returns, and goes out otherwise."""
	return "Receive" if (invoice_doctype == "Books Sales Invoice") != is_return else "Pay"


def reference_sign(payment_type, invoice_doctype, return_against):
	"""1 for an invoice of the payment's type, -1 for one it nets off, like a sale's credit note in a receipt."""
	if not payment_type or payment_type_for(invoice_doctype, bool(return_against)) == payment_type:
		return 1
	return -1


def netted_references(payment):
	"""The (doctype, name) of the invoices a payment nets off, by their negative allocation."""
	return {
		(row.reference_type, row.reference_name)
		for row in payment.payment_references
		if as_decimal(row.amount) < 0
	}


def map_invoice_payment(invoice_doctype, invoice_name, ignore_permissions=False):
	"""Return an unsaved payment that settles the invoice's outstanding amount."""
	return get_mapped_doc(
		invoice_doctype,
		invoice_name,
		{
			invoice_doctype: {
				"doctype": "Books Payment",
				"validation": {"docstatus": ["=", 1]},
				"field_no_map": ["date", "number_series", "attachment"],
			},
			"Books Tax Summary": {"doctype": "Books Tax Summary", "ignore": True},
		},
		postprocess=_settle_invoice,
		ignore_permissions=ignore_permissions,
	)


def _settle_invoice(invoice, payment):
	outstanding = settlement.due(invoice)
	if not outstanding:
		frappe.throw(_("Invoice {0} has no outstanding amount.").format(invoice.name))
	account = _settling_account(invoice)
	payment.update(
		{
			"payment_type": payment_type_for(invoice.doctype, bool(invoice.return_against)),
			"payment_method": _settling_method(account),
			"payment_account": account,
			"amount": outstanding,
		}
	)
	payment.append(
		"payment_references",
		{"reference_type": invoice.doctype, "reference_name": invoice.name, "amount": outstanding},
	)


def validate_payment_details(payment_method, reference_id, clearance_date):
	"""A non-cash payment needs a reference number, and its method may need a clearance date."""
	method = frappe.db.get_value(
		"Books Payment Method", payment_method, ["type", "requires_clearance_date"], as_dict=True
	)
	if not method:
		return
	if method.type != "Cash" and not reference_id:
		frappe.throw(_("Please enter a reference number."))
	if method.requires_clearance_date and not clearance_date:
		frappe.throw(_("Please select a clearance date."))


def default_payment_account(invoice_doctype) -> str | None:
	"""Return the Books Defaults account that pays invoices of the doctype."""
	fieldname = (
		"purchase_payment_account" if invoice_doctype == "Books Purchase Invoice" else "sales_payment_account"
	)
	return frappe.db.get_single_value("Books Defaults", fieldname)


def _settling_account(invoice):
	if invoice.get("is_pos") and open_shift_name():
		return counter_cash_account()
	account = default_payment_account(invoice.doctype) or frappe.db.get_value(
		"Books Payment Method", "Cash", "account"
	)
	if not account:
		frappe.throw(_("Set a default payment account in Books Defaults."))
	return account


def _settling_method(account):
	"""Return the oldest payment method of the account's type: Cash for cash, Bank for bank."""
	account_type = frappe.db.get_value("Books Account", account, "account_type")
	method = frappe.db.get_value(
		"Books Payment Method", {"type": account_type}, "name", order_by="creation asc"
	)
	if not method:
		frappe.throw(_("Add a {0} payment method to pay from {1}.").format(_(account_type), account))
	return method
