"""Payment entry validation, posting, and allocation behavior."""

from collections import defaultdict

import frappe
from frappe import _
from frappe.model.base_document import get_controller
from frappe.model.document import Document
from frappe.model.mapper import get_mapped_doc

from frappe_books.accounting import settlement
from frappe_books.accounting.accounts import (
	PARTY_ACCOUNT_TYPES,
	PAYMENT_ACCOUNT_TYPES,
	default_party_account,
	latest_ledger_account,
	mode_of_payment_account,
	validate_account,
	validate_party_account,
	validate_payment_account,
	validate_row_accounts,
)
from frappe_books.accounting.ledger import LedgerPosting, delete_entries, reverse_entries
from frappe_books.accounting.money import as_decimal, rounded, sum_decimal, validate_number_sizes
from frappe_books.accounting.party import party_account
from frappe_books.accounting.taxes import tax_posting_groups
from frappe_books.commerce.pos import counter_cash_account, open_shift_name, takes_counter_cash
from frappe_books.company import company_value
from frappe_books.permissions import check_preview_permission
from frappe_books.preview import Edits, clear_followers, clear_row_followers
from frappe_books.series import SeriesNamingMixin
from frappe_books.status import StatusMixin

INTERNAL_TRANSFER = "Internal Transfer"
# Money comes in from customers and goes out to suppliers.
PAYMENT_PARTY_TYPES = {"Receive": "Books Customer", "Pay": "Books Supplier"}
REFERENCE_DOCTYPES = ("Books Sales Invoice", "Books Purchase Invoice")
# Deductions are debited, so they add to what a receipt settles and take from what a payment does, as in ERPNext.
DEDUCTION_SIGNS = {"Receive": 1, "Pay": -1}
# A reference takes its invoice's amounts again when its invoice changes.
REFERENCE_FOLLOWS = dict.fromkeys(
	("reference_doctype", "reference_name"), ("total_amount", "outstanding_amount", "allocated_amount")
)


def party_account_field(payment_type) -> str | None:
	"""The field of the party's ledger: money comes from a customer's and goes to a supplier's."""
	return {"Receive": "paid_from", "Pay": "paid_to"}.get(payment_type)


def payment_account_field(payment_type) -> str:
	"""The field of the cash or bank account that the mode of payment fills, as ERPNext's form does."""
	return "paid_to" if payment_type == "Receive" else "paid_from"


class PaymentController(StatusMixin, SeriesNamingMixin, Document):
	def before_validate(self):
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
		if self.payment_type == INTERNAL_TRANSFER:
			# The form hides what a transfer cannot have, so it goes.
			self.set("references", [])
			self.set("deductions", [])
		self.follow_edits(Edits(changed))
		self.round_amounts()
		self.set_missing_values()
		# The fills show what the invoices hold, which only their readers may see.
		for row in self.references:
			if row.reference_name:
				frappe.has_permission(row.reference_doctype, "read", doc=row.reference_name, throw=True)
		self.settle_only_reference()
		self.set_totals()
		validate_reference_allocations(self)

	def follow_edits(self, edits):
		"""Clear what follows the edits, and sign a typed write-off by the payment type."""
		edited = edits.fields | self.turn_by_references(edits.fields)
		clear_followers(self, edited, self.follows)
		clear_row_followers(self, edits, "references", REFERENCE_FOLLOWS)
		if edited & {"write_off", "payment_type"}:
			self.sign_write_off()

	def turn_by_references(self, edited):
		"""Take the type that edited references give; a new type is an edit of it, so both accounts refill."""
		if "references" not in edited:
			return set()
		self.set_reference_doctypes()
		invoice = self.get_first_invoice()
		payment_type = invoice and _default_payment_type(None, invoice)
		if not payment_type or payment_type == self.payment_type:
			return set()
		self.payment_type = payment_type
		return {"payment_type"}

	@property
	def follows(self):
		"""What the server fills again: accounts after the party, type or mode, and the amount after the references.

		The references also give the type and the party's ledger, unless no invoice does.
		"""
		has_invoice = bool(self.references and self.references[0].reference_name)
		party_account_fieldname = party_account_field(self.payment_type)
		party_account = (party_account_fieldname,) if party_account_fieldname else ()
		reference_follows = (
			("paid_amount", "payment_type", *party_account) if has_invoice else ("paid_amount",)
		)
		return {
			"party_type": ("payment_type", "paid_from", "paid_to"),
			"payment_type": ("paid_from", "paid_to"),
			"party": party_account,
			"mode_of_payment": (payment_account_field(self.payment_type),),
			"references": reference_follows,
		}

	def sign_write_off(self):
		"""The form's write-off is a positive amount; it settles more of what the party owes, as a deduction."""
		sign = DEDUCTION_SIGNS.get(self.payment_type, 1)
		for row in self.deductions:
			row.amount = sign * abs(as_decimal(row.amount))

	@property
	def party_amount(self):
		"""What the party is settled by: the paid amount and the deductions."""
		deducted = sum_decimal(row.amount for row in self.deductions)
		return as_decimal(self.paid_amount) + DEDUCTION_SIGNS.get(self.payment_type, 0) * deducted

	def round_amounts(self):
		"""Round the typed amounts to the currency, so the invoices settle by what the ledger posts."""
		self.paid_amount = rounded(self.paid_amount)
		for row in self.references:
			row.allocated_amount = rounded(row.allocated_amount)
		for row in self.deductions:
			row.amount = rounded(row.amount)

	def settle_only_reference(self):
		"""In the form, a payment's only reference takes all it settles, up to what its invoice owes, as a
		save allocates it; the rest stays unallocated, as in ERPNext.

		A write-off that would settle more than the invoice owes comes off the paid amount, as in the Books app.
		"""
		if len(self.references) != 1 or not self.paid_amount:
			return
		row = self.references[0]
		outstanding = as_decimal(row.outstanding_amount)
		excess = self.party_amount - outstanding
		if row.reference_name and excess > 0 and as_decimal(self.paid_amount) <= outstanding:
			self.paid_amount = rounded(as_decimal(self.paid_amount) - excess)
		allocated = min(self.party_amount, outstanding) if row.reference_name else self.party_amount
		row.allocated_amount = rounded(allocated)

	def set_missing_values(self):
		"""Fill the party, payment type, accounts and amounts the way the Books app does while editing."""
		if self.payment_type == INTERNAL_TRANSFER:
			self.party_type = self.party = None
		self.party_type = self.party_type or PAYMENT_PARTY_TYPES.get(self.payment_type)
		self.set_reference_doctypes()
		invoice = self.get_first_invoice()
		if invoice and self.payment_type != INTERNAL_TRANSFER:
			self.party_type = self.party_type or invoice.party_type
			self.party = self.party or invoice.party
		self.payment_type = self.payment_type or _default_payment_type(self.party_type, invoice)
		self.set_accounts(invoice)
		self.set_reference_details()
		self.set_deduction_accounts()
		self.set_amounts()

	def set_accounts(self, invoice):
		"""Fill the accounts the payment type points to; without a type, neither is known."""
		if not self.payment_type:
			return
		if fieldname := party_account_field(self.payment_type):
			account = _default_party_account(self.get_party_account(), invoice, self.payment_type)
			self.set(fieldname, self.get(fieldname) or account)
		fieldname = payment_account_field(self.payment_type)
		self.set(
			fieldname, self.get(fieldname) or mode_payment_account(self.mode_of_payment, invoice, self.owner)
		)

	def get_party_account(self):
		if self.party_type in PARTY_ACCOUNT_TYPES and self.party:
			return party_account(self.party_type, self.party)

	def set_reference_doctypes(self):
		"""A reference without a type is a supplier's purchase invoice, else a sales invoice."""
		is_supplier = self.party_type == "Books Supplier"
		doctype = "Books Purchase Invoice" if is_supplier else "Books Sales Invoice"
		for row in self.references:
			row.reference_doctype = row.reference_doctype or doctype

	def set_reference_details(self):
		"""Show each invoice's total and what it owes, and allocate it that unless an amount is set."""
		invoices = _reference_invoices(self.references)
		for row in self.references:
			invoice = invoices.get((row.reference_doctype, row.reference_name))
			if invoice:
				row.total_amount = abs(as_decimal(invoice.base_grand_total))
				sign = reference_sign(self.payment_type, row.reference_doctype, invoice.return_against)
				row.outstanding_amount = sign * settlement.due(invoice)
				row.allocated_amount = row.allocated_amount or row.outstanding_amount

	def set_deduction_accounts(self):
		"""A write-off without an account goes to the company's write-off account."""
		if all(row.account for row in self.deductions):
			return
		account = company_value("write_off_account")
		if not account:
			frappe.throw(_("Set a write-off account in Books Company."))
		for row in self.deductions:
			row.account = row.account or account

	def set_amounts(self):
		"""Pay what is allocated unless an amount is set; Books has one currency, so it is also received."""
		if not self.paid_amount:
			allocated = sum_decimal(row.allocated_amount for row in self.references)
			self.paid_amount = rounded(allocated - (self.party_amount - as_decimal(self.paid_amount)))
		self.set_totals()

	def set_totals(self):
		self.received_amount = self.paid_amount
		self.total_allocated_amount = sum_decimal(row.allocated_amount for row in self.references)
		self.unallocated_amount = rounded(self.party_amount - as_decimal(self.total_allocated_amount))

	def get_first_invoice(self):
		"""Return the doctype, party, return link, account and POS flag of the first referenced invoice."""
		row = self.references[0] if self.references else None
		if not row or row.reference_doctype not in REFERENCE_DOCTYPES:
			return None
		controller = get_controller(row.reference_doctype)
		fields = [controller.party_field, "return_against", f"{controller.party_account_field} as account"]
		if row.reference_doctype == "Books Sales Invoice":
			fields.append("is_pos")
		invoice = frappe.db.get_value(row.reference_doctype, row.reference_name, fields, as_dict=True)
		return invoice and frappe._dict(
			invoice,
			doctype=row.reference_doctype,
			party_type=controller.party_type,
			party=invoice[controller.party_field],
		)

	def validate(self):
		validate_number_sizes(self)
		if as_decimal(self.paid_amount) <= 0:
			frappe.throw(_("Payment amount must be greater than zero."))
		if self.party_amount <= 0:
			frappe.throw(_("The amount settled, after the write-off, must be greater than zero."))
		if self.paid_from == self.paid_to:
			frappe.throw(_("The From and To accounts cannot be the same."))
		self.validate_accounts()
		validate_reference_allocations(self)
		validate_payment_details(self.mode_of_payment, self.reference_no, self.clearance_date)
		allocations = _validate_allocations(self)
		self.validate_counter_account([invoice for invoice, _amount in allocations])
		self.set("realised_taxes", _realised_taxes(allocations))

	def validate_accounts(self):
		"""The party's ledger is its receivable or payable; the cash or bank suits the mode of payment."""
		method_type = self.mode_of_payment and frappe.get_cached_value(
			"Books Mode of Payment", self.mode_of_payment, "type"
		)
		validate_payment_account(self, payment_account_field(self.payment_type), method_type)
		if self.payment_type == INTERNAL_TRANSFER:
			self.validate_transfer()
			return
		if self.party_type not in PARTY_ACCOUNT_TYPES:
			frappe.throw(_("Party Type must be Customer or Supplier."))
		if not self.party:
			frappe.throw(_("Party is mandatory."))
		validate_party_account(self, party_account_field(self.payment_type), self.party_type)
		# A deduction writes off what is not paid, as an expense or a reduced income.
		validate_row_accounts(self.deductions, "account", root_types=("Expense", "Income"))

	def validate_transfer(self):
		"""A transfer moves money between the company's own cash and bank accounts."""
		if self.references or self.deductions:
			frappe.throw(_("An internal transfer cannot settle invoices or write off amounts."))
		validate_account(self, "paid_to", PAYMENT_ACCOUNT_TYPES)

	def validate_counter_account(self, invoices):
		"""The counter takes the cash for POS invoices paid during the payer's open shift, and only that."""
		if self.payment_type == INTERNAL_TRANSFER:
			return
		account = self.get(payment_account_field(self.payment_type))
		if takes_counter_cash(invoices, self.mode_of_payment, self.owner):
			counter = counter_cash_account()
			if account != counter:
				frappe.throw(
					_("Cash payments for POS invoices must use the counter cash account {0}.").format(counter)
				)
		elif _is_counter_only(account, self.mode_of_payment):
			frappe.throw(
				_(
					"Only cash for POS invoices, paid during your open POS shift, goes to the counter cash account {0}."
				).format(account)
			)

	def on_submit(self):
		# The party's account moves by what settles it, the cash or bank by what is paid.
		paid, settled = self.paid_amount, self.party_amount
		debit, credit = (paid, settled) if self.payment_type == "Receive" else (settled, paid)
		posting = LedgerPosting(self)
		posting.debit(self.paid_to, debit, self._party_on("paid_to"))
		posting.credit(self.paid_from, credit, self._party_on("paid_from"))
		_post_deductions(self, posting)
		_post_taxes(self, posting)
		posting.post()
		self.settle_references(reverse=False)

	def _party_on(self, fieldname):
		"""The party, on its own ledger's entry only, as ERPNext posts it; the cash or bank entry has none."""
		return self.party if fieldname == party_account_field(self.payment_type) else None

	def on_cancel(self):
		reverse_entries(self)
		self.settle_references(reverse=True)

	def settle_references(self, reverse):
		"""Settle each referenced invoice by its allocation, or take it back, and show what it owes now."""
		for row in self.references:
			invoice = frappe.get_doc(row.reference_doctype, row.reference_name, for_update=True)
			settlement.settle(invoice, abs(as_decimal(row.allocated_amount)), reverse)
			sign = reference_sign(self.payment_type, invoice.doctype, invoice.return_against)
			row.db_set("outstanding_amount", sign * settlement.due(invoice), update_modified=False)
		settlement.refresh_party(self.party_type, self.party)

	def on_trash(self):
		delete_entries(self)


def validate_reference_allocations(payment):
	"""No invoice may be referenced twice, nor take more than it owes, either way, as ERPNext checks each row;
	one that owes nothing must go."""
	references = set()
	for row in payment.references:
		key = (row.reference_doctype, row.reference_name)
		if row.reference_name and key in references:
			frappe.throw(_("Row #{0}: Duplicate entry in References {1} {2}").format(row.idx, *key))
		references.add(key)
		allocated, outstanding = as_decimal(row.allocated_amount), as_decimal(row.outstanding_amount)
		if row.reference_name and not outstanding:
			frappe.throw(
				_("Row #{0}: Invoice {1} is already settled. Remove it.").format(row.idx, row.reference_name)
			)
		if row.reference_name and abs(allocated) > abs(outstanding):
			frappe.throw(
				_("Row #{0}: Allocated Amount cannot be greater than outstanding amount.").format(row.idx)
			)


def _reference_invoices(rows):
	"""The total and outstanding amount of each referenced invoice, by (doctype, name), a query per doctype."""
	names = defaultdict(set)
	for row in rows:
		if row.reference_doctype in REFERENCE_DOCTYPES and row.reference_name:
			names[row.reference_doctype].add(row.reference_name)
	invoices = {}
	for doctype, doctype_names in names.items():
		for invoice in frappe.get_all(
			doctype,
			filters={"name": ["in", list(doctype_names)]},
			fields=["name", "base_grand_total", "outstanding_amount", "return_against"],
		):
			invoices[doctype, invoice.name] = invoice
	return invoices


def _default_payment_type(party_type, invoice):
	if invoice:
		return payment_type_for(invoice.doctype, bool(invoice.return_against))
	if party_type:
		return "Pay" if party_type == "Books Supplier" else "Receive"
	return None


def _default_party_account(party_account, invoice, payment_type):
	"""The invoice's ledger, else the party's, else the company's default payable or receivable one."""
	if invoice:
		return invoice.account
	if party_account:
		return party_account
	return default_party_account("Payable" if payment_type == "Pay" else "Receivable")


def mode_payment_account(mode_of_payment, invoice=None, payer=None):
	"""POS cash goes to the counter during the payer's open shift, other payments to the mode's account,
	else the newest ledger of the mode's kind."""
	method_type = mode_of_payment and frappe.db.get_value("Books Mode of Payment", mode_of_payment, "type")
	if not method_type:
		return None
	if invoice and takes_counter_cash([invoice], mode_of_payment, payer):
		return counter_cash_account()
	return mode_of_payment_account(mode_of_payment) or latest_ledger_account(
		"Cash" if method_type == "Cash" else "Bank"
	)


def _is_counter_only(account, mode_of_payment):
	"""Whether the account is the POS counter and not also the mode's own account, which a counter can be."""
	counter = frappe.db.get_single_value("Books POS Settings", "cash_account")
	return bool(counter) and account == counter and account != mode_of_payment_account(mode_of_payment)


def _validate_allocations(payment):
	"""Lock and check each referenced invoice by its row, as each invoice has one row."""
	allocations = []
	for row in payment.references:
		amount = as_decimal(row.allocated_amount)
		if not amount:
			frappe.throw(_("Allocated amounts must be greater than zero."))
		invoice = _referenced_invoice(payment, row.reference_doctype, row.reference_name)
		_validate_allocation(payment, invoice, amount)
		allocations.append((invoice, amount))
	total = sum_decimal(amount for _invoice, amount in allocations)
	if total > payment.party_amount:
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
	if abs(amount) > settlement.due(invoice):
		frappe.throw(_("Allocated amount exceeds the invoice outstanding amount."))
	_validate_party_account(payment, invoice)


def _validate_party_account(payment, invoice):
	"""A payment settles an invoice on the ledger the invoice posted to, as ERPNext checks."""
	account = invoice.get(invoice.party_account_field)
	payment_account = payment.get(party_account_field(payment.payment_type))
	if account != payment_account:
		frappe.throw(
			_("Invoice {0} is associated with {1}, but Party Account is {2}.").format(
				invoice.name, account, payment_account
			)
		)


def _referenced_invoice(payment, doctype, name):
	if doctype not in REFERENCE_DOCTYPES:
		frappe.throw(_("Select a sales or purchase invoice reference."))
	invoice = frappe.get_doc(doctype, name, for_update=True, check_permission="read")
	if invoice.docstatus != 1:
		frappe.throw(_("Submit invoice {0} before allocating a payment to it.").format(name))
	if (invoice.party_type, invoice.party) != (payment.party_type, payment.party):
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
	rates = {}
	for tax in invoice.taxes:
		rates.setdefault(tax.account_head, tax.rate)
	return [
		{
			"reference_doctype": invoice.doctype,
			"reference_name": invoice.name,
			"account": payment_accounts[account],
			"from_account": account,
			"rate": rates[account],
			"amount": rounded(posted * paid / total) - realised[invoice.doctype, invoice.name, account],
		}
		for account, posted in _posted_taxes(invoice, payment_accounts).items()
	]


def _posted_taxes(invoice, accounts):
	"""The base-currency tax the invoice posted to each of the accounts, as its ledger rounds it: an entry
	per account and side."""
	rate = as_decimal(invoice.conversion_rate or 1)
	posted = defaultdict(as_decimal)
	for (account, _is_negative), indexes in tax_posting_groups(invoice.taxes).items():
		if account in accounts:
			tax = sum_decimal(settlement.signed(invoice, invoice.taxes[i].tax_amount) for i in indexes)
			posted[account] += rounded(tax * rate)
	return posted


def _realised_so_far(invoices):
	"""The tax that submitted payments realised, by invoice and tax account, read with a locking read: an
	earlier read's snapshot can miss a payment that settled the locked invoice since."""
	realised = defaultdict(as_decimal)
	if not invoices:
		return realised
	rows = frappe.db.get_values(
		"Books Realised Tax",
		{
			"parenttype": "Books Payment Entry",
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
	base_tax = settlement.signed(invoice, tax.tax_amount) * as_decimal(invoice.conversion_rate or 1)
	return rounded(base_tax * amount / total)


def _tax_payment_accounts(invoice):
	"""Map each invoice tax account to the account its tax moves to on payment."""
	accounts = {}
	for tax_name in {row.item_tax_template for row in invoice.items if row.item_tax_template}:
		for detail in frappe.get_cached_doc("Books Item Tax Template", tax_name).taxes:
			if not detail.payment_account:
				continue
			if accounts.setdefault(detail.tax_type, detail.payment_account) != detail.payment_account:
				frappe.throw(
					_("Tax account {0} moves to more than one payment account.").format(detail.tax_type)
				)
	return accounts


def _post_taxes(payment, posting):
	"""Move each realised tax from its invoice account to its payment account, as a payment of its invoice's own
	type would; a negative one, like a withholding, moves the other way, as an invoice posts it."""
	netted = netted_references(payment)
	for tax in payment.realised_taxes:
		is_netted = (tax.reference_doctype, tax.reference_name) in netted
		receives = (payment.payment_type == "Receive") != is_netted
		amount = as_decimal(tax.amount) if receives else -as_decimal(tax.amount)
		debit, credit = (tax.from_account, tax.account) if amount > 0 else (tax.account, tax.from_account)
		posting.debit(debit, abs(amount))
		posting.credit(credit, abs(amount))


def _post_deductions(payment, posting):
	"""Deductions are debited, and a negative one credited, as ERPNext posts them."""
	for row in payment.deductions:
		amount = as_decimal(row.amount)
		(posting.debit if amount > 0 else posting.credit)(row.account, abs(amount))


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
		(row.reference_doctype, row.reference_name)
		for row in payment.references
		if as_decimal(row.allocated_amount) < 0
	}


def map_invoice_payment(invoice_doctype, invoice_name, ignore_permissions=False):
	"""Return an unsaved payment that settles the invoice's outstanding amount from the default account."""
	return _map_payment(invoice_doctype, invoice_name, ignore_permissions, _settle_from_default)


def _map_payment(invoice_doctype, invoice_name, ignore_permissions, postprocess):
	return get_mapped_doc(
		invoice_doctype,
		invoice_name,
		{
			invoice_doctype: {
				"doctype": "Books Payment Entry",
				"validation": {"docstatus": ["=", 1]},
				# A payment is dated when it is made.
				"field_no_map": ["posting_date", "naming_series"],
			},
		},
		postprocess=postprocess,
		ignore_permissions=ignore_permissions,
	)


def submit_invoice_payment(invoice, tender=None):
	"""Submit a payment of the invoice by the tender, else of all it owes, and return its name.

	It skips the payment's permission checks, so the caller must have the right to settle the invoice.
	"""
	# A tender names its own method and account, so it needs no default.
	postprocess = _settle_invoice if tender else _settle_from_default
	payment = _map_payment(invoice.doctype, invoice.name, True, postprocess)
	payment.flags.ignore_permissions = True
	if tender:
		_pay_by_tender(payment, invoice, tender)
	else:
		# No one enters a bank reference or clearance for an automatic payment: it refers to
		# the invoice and clears as it is made.
		payment.reference_no = invoice.name
		payment.clearance_date = payment.posting_date
	payment.insert()
	payment.submit()
	settlement.reload_balance(invoice)
	return payment.name


def _pay_by_tender(payment, invoice, tender):
	"""Pay the tender's amount by its method, to the method's account, with its reference and clearance."""
	account = mode_payment_account(tender.mode_of_payment, invoice)
	payment.update(
		{
			"mode_of_payment": tender.mode_of_payment,
			payment_account_field(payment.payment_type): account,
			"paid_amount": tender.amount,
			"reference_no": tender.reference_no,
			"clearance_date": tender.clearance_date,
		}
	)
	payment.references[0].allocated_amount = tender.amount


def _settle_from_default(invoice, payment):
	"""Settle the invoice from the default account, by the oldest method of its type."""
	_settle_invoice(invoice, payment)
	account = _settling_account(invoice)
	payment.update(
		{
			"mode_of_payment": _settling_method(account),
			payment_account_field(payment.payment_type): account,
		}
	)


def _settle_invoice(invoice, payment):
	outstanding = settlement.due(invoice)
	if not outstanding:
		frappe.throw(_("Invoice {0} has no outstanding amount.").format(invoice.name))
	payment.update(
		{
			"payment_type": payment_type_for(invoice.doctype, bool(invoice.return_against)),
			"party_type": invoice.party_type,
			"party": invoice.party,
			"paid_amount": outstanding,
		}
	)
	payment.append(
		"references",
		{
			"reference_doctype": invoice.doctype,
			"reference_name": invoice.name,
			"allocated_amount": outstanding,
		},
	)


def validate_payment_details(mode_of_payment, reference_no, clearance_date):
	"""A non-cash payment needs a reference number, and its mode may need a clearance date."""
	method = frappe.db.get_value(
		"Books Mode of Payment", mode_of_payment, ["type", "requires_clearance_date"], as_dict=True
	)
	if not method:
		return
	if method.type != "Cash" and not reference_no:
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
	"""The account a mapped payment starts with: a draft default, not a rule the payment must follow."""
	if invoice.get("is_pos") and open_shift_name():
		return counter_cash_account()
	account = default_payment_account(invoice.doctype) or mode_of_payment_account("Cash")
	if not account:
		frappe.throw(_("Set a default payment account in Books Defaults."))
	return account


def _settling_method(account):
	"""Return the oldest mode of payment of the account's type: Cash for cash, Bank for bank."""
	account_type = frappe.db.get_value("Books Account", account, "account_type")
	method = frappe.db.get_value(
		"Books Mode of Payment", {"type": account_type}, "name", order_by="creation asc"
	)
	if not method:
		frappe.throw(_("Add a {0} payment method to pay from {1}.").format(_(account_type), account))
	return method
