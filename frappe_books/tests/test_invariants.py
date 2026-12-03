"""Rules that hold for any documents users make, checked on generated ones.

CI runs a few seeds; set BOOKS_INVARIANT_SEEDS, e.g. "1-300" or "7,42", to run others.
"""

import os
from collections import defaultdict
from decimal import Decimal

import frappe
from frappe.model.base_document import get_controller
from frappe.tests import IntegrationTestCase

from frappe_books.accounting.money import as_decimal, currency_unit, field_rounded, rounded
from frappe_books.accounting.returns import RETURN_LINK_FIELDS
from frappe_books.tests.document_generator import PURCHASE, RECEIPT, SALE, SHIPMENT, DocumentGenerator

PAYMENT, JOURNAL, STOCK_ENTRY = "Books Payment Entry", "Books Journal Entry", "Books Stock Entry"
DOCUMENTS = (SALE, PURCHASE, PAYMENT, JOURNAL, STOCK_ENTRY, SHIPMENT, RECEIPT)
INVOICES = (SALE, PURCHASE)
GL, SLE = "Books GL Entry", "Books Stock Ledger Entry"
NUMBER_FIELDTYPES = ("Currency", "Float", "Percent")
# Stock ledger rates are per unit and value stock unrounded, as ERPNext's are.
UNROUNDED_FIELDS = {SLE: {"incoming_rate", "outgoing_rate"}}


def invariant_seeds():
	seeds = []
	for part in os.environ.get("BOOKS_INVARIANT_SEEDS", "1-6").split(","):
		start, _dash, end = part.partition("-")
		seeds += range(int(start), int(end or start) + 1)
	return seeds


class IntegrationTestInvariants(IntegrationTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.runs = [DocumentGenerator(seed).run() for seed in invariant_seeds()]

	def test_every_voucher_balances(self):
		self.assert_holds(unbalanced_vouchers)

	def test_the_whole_ledger_balances(self):
		[[debit, credit]] = frappe.db.sql("select sum(debit), sum(credit) from `tabBooks GL Entry`")
		self.assertEqual(as_decimal(debit), as_decimal(credit))

	def test_cancelled_documents_leave_nothing_behind(self):
		self.assert_holds(cancelled_leftovers)

	def test_party_balances_are_open_invoices_less_unallocated_payments(self):
		self.assert_holds(party_balance_mismatches)

	def test_invoice_totals_outstanding_and_status_agree(self):
		self.assert_holds(invoice_mismatches)

	def test_returns_never_exceed_what_was_sold_or_bought(self):
		self.assert_holds(excess_returns)

	def test_stock_ledger_balances_add_up_and_never_go_negative(self):
		self.assert_holds(stock_ledger_mismatches)

	def test_stock_value_matches_the_stock_account(self):
		self.assert_holds(stock_value_mismatches)

	def test_realised_tax_is_at_most_the_tax_and_all_of_it_once_paid(self):
		self.assert_holds(realised_tax_mismatches)

	def test_stored_numbers_keep_their_field_precision(self):
		self.assert_holds(unrounded_numbers)

	def assert_holds(self, check):
		violations = [f"seed {run.seed}: {violation}" for run in self.runs for violation in check(run)]
		self.assertFalse(violations, "\n".join(violations))


def unbalanced_vouchers(run):
	totals = defaultdict(Decimal)
	for entry in created(run, GL, ["voucher_type", "voucher_no", "debit", "credit"]):
		totals[entry.voucher_type, entry.voucher_no] += as_decimal(entry.debit) - as_decimal(entry.credit)
	return [f"{doctype} {name} is off by {total}" for (doctype, name), total in totals.items() if total]


def cancelled_leftovers(run):
	"""A cancelled document's ledger entries are all cancelled and net to zero per account; it has no stock entries."""
	violations = []
	for doctype, name in documents(run, docstatus=2):
		filters = {"voucher_type": doctype, "voucher_no": name}
		net = defaultdict(Decimal)
		for entry in frappe.get_all(
			GL, filters=filters, fields=["account", "debit", "credit", "is_cancelled"]
		):
			net[entry.account] += as_decimal(entry.debit) - as_decimal(entry.credit)
			if not entry.is_cancelled:
				violations.append(f"{doctype} {name} keeps a live ledger entry on {entry.account}")
		violations += [
			f"{doctype} {name} leaves {value} on {account}" for account, value in net.items() if value
		]
		if frappe.db.exists(SLE, filters):
			violations.append(f"{doctype} {name} keeps stock ledger entries")
	return violations


def party_balance_mismatches(run):
	"""A party's ledger balance is what its submitted invoices owe, less what its payments left unallocated,
	plus its journal entries, as ERPNext's party balance and outstanding agree."""
	violations = []
	for party_type, parties in (("Books Customer", run.customers), ("Books Supplier", run.suppliers)):
		# A customer's balance is a debit, a supplier's a credit.
		sign = 1 if party_type == "Books Customer" else -1
		for party in parties:
			ledger = sign * net_debit(GL, {"party_type": party_type, "party": party})
			owed = invoice_outstanding(party_type, party)
			expected = owed - unallocated(party_type, party) + sign * journal_balance(party_type, party)
			if ledger != expected:
				violations.append(f"{party} has a ledger balance of {ledger}, not {expected}")
			stored = as_decimal(frappe.db.get_value(party_type, party, "outstanding_amount"))
			if stored != owed:
				violations.append(f"{party} stores {stored} outstanding, not {owed}")
	return violations


def invoice_outstanding(party_type, party):
	doctype = SALE if party_type == "Books Customer" else PURCHASE
	party_field = get_controller(doctype).party_field
	values = frappe.get_all(doctype, filters={party_field: party, "docstatus": 1}, pluck="outstanding_amount")
	return sum(map(as_decimal, values), Decimal(0))


def unallocated(party_type, party):
	"""What the party's payments did not allocate, signed as it counts on what the party owes."""
	settles = "Receive" if party_type == "Books Customer" else "Pay"
	payments = frappe.get_all(
		PAYMENT,
		filters={"party_type": party_type, "party": party, "docstatus": 1},
		fields=["payment_type", "unallocated_amount"],
	)
	return sum(
		(as_decimal(row.unallocated_amount) * (1 if row.payment_type == settles else -1) for row in payments),
		Decimal(0),
	)


def journal_balance(party_type, party):
	return net_debit(
		"Books Journal Entry Account", {"party_type": party_type, "party": party, "docstatus": 1}
	)


def invoice_mismatches(run):
	violations = []
	for doctype, name in documents(run, docstatus=["!=", 2], doctypes=INVOICES):
		invoice = frappe.get_doc(doctype, name)
		violations += [f"{doctype} {name}: {problem}" for problem in invoice_problems(invoice)]
	return violations


def invoice_problems(invoice):
	currency = invoice.currency
	net_total = sum((as_decimal(row.amount) for row in invoice.items), Decimal(0))
	taxes = sum((as_decimal(tax.tax_amount) for tax in invoice.taxes), Decimal(0))
	problems = [problem for row in invoice.items for problem in row_problems(invoice, row)]
	if as_decimal(invoice.net_total) != net_total:
		problems.append(f"net total {invoice.net_total} is not the rows' {net_total}")
	if as_decimal(invoice.total_taxes_and_charges) != taxes:
		problems.append(f"taxes {invoice.total_taxes_and_charges} are not the rows' {taxes}")
	discount = after_tax_discount(invoice)
	gap = abs(as_decimal(invoice.grand_total) - (net_total + taxes - discount))
	# A discount after tax is stored per unit, rounded, so each unit and row may be half a cent off.
	units = sum((abs(as_decimal(row.qty)) + 1 for row in invoice.items), Decimal(0))
	tolerance = units * currency_unit(currency) / 2
	if gap > (tolerance if invoice.discount_after_tax else 0):
		problems.append(f"grand total {invoice.grand_total} is not {net_total} + {taxes} - {discount}")
	base = rounded(as_decimal(invoice.grand_total) * as_decimal(invoice.conversion_rate))
	if as_decimal(invoice.base_grand_total) != base:
		problems.append(f"base grand total {invoice.base_grand_total} is not {base}")
	if invoice.docstatus == 1:
		problems += outstanding_problems(invoice)
	return problems


def row_problems(invoice, row):
	problems = []
	price = as_decimal(row.price_list_rate)
	percentage = as_decimal(row.discount_percentage)
	if invoice.discount_after_tax:
		rate = price
	elif percentage:
		rate = price * (1 - percentage / 100)
	else:
		rate = price - as_decimal(row.discount_amount)
	if as_decimal(row.rate) != field_rounded(row, "rate", rate):
		problems.append(f"row {row.idx} rate {row.rate} is not {rate}")
	amount = rounded(as_decimal(row.rate) * as_decimal(row.qty), invoice.currency)
	if as_decimal(row.amount) != amount:
		problems.append(f"row {row.idx} amount {row.amount} is not {amount}")
	return problems


def after_tax_discount(invoice):
	"""The discounts after tax, as the rows store them per unit; signed like the total."""
	if not invoice.discount_after_tax:
		return Decimal(0)
	return sum((as_decimal(row.discount_amount) * as_decimal(row.qty) for row in invoice.items), Decimal(0))


def outstanding_problems(invoice):
	"""What a submitted invoice owes is its total less its payments, between zero and its total, and
	its ledger and status agree."""
	problems = []
	total = as_decimal(invoice.base_grand_total) - as_decimal(invoice.get("loyalty_amount"))
	sign = -1 if invoice.is_return else 1
	allocated = sum(
		map(
			as_decimal,
			frappe.get_all(
				"Books Payment Entry Reference",
				filters={
					"reference_doctype": invoice.doctype,
					"reference_name": invoice.name,
					"docstatus": 1,
				},
				pluck="allocated_amount",
			),
		),
		Decimal(0),
	)
	outstanding = as_decimal(invoice.outstanding_amount)
	if outstanding != total - sign * allocated:
		problems.append(f"outstanding {outstanding} is not {total} less {allocated} paid")
	if not 0 <= sign * outstanding <= sign * total:
		problems.append(f"outstanding {outstanding} is outside 0 to {total}")
	party_account = invoice.get(get_controller(invoice.doctype).party_account_field)
	posted = net_debit(
		GL, {"voucher_type": invoice.doctype, "voucher_no": invoice.name, "account": party_account}
	)
	posted = -posted if invoice.doctype == PURCHASE else posted
	if as_decimal(invoice.base_grand_total) and posted != as_decimal(invoice.base_grand_total):
		problems.append(f"posts {posted} to the party, not {invoice.base_grand_total}")
	if invoice.status not in expected_statuses(invoice, outstanding, total):
		problems.append(f"status {invoice.status} does not suit outstanding {outstanding} of {total}")
	return problems


def expected_statuses(invoice, outstanding, total):
	if invoice.is_return:
		return {"Return"}
	returned = {"Credit Note Issued", "Debit Note Issued"}
	if not outstanding:
		return {"Paid", *returned}
	if invoice.is_fully_returned:
		return returned
	return {"Unpaid"} if outstanding == total else {"Partly Paid"}


def excess_returns(run):
	"""Returns take back at most each item's and each row's quantity, net of earlier returns, and the
	original's value."""
	violations = []
	for doctype, name in documents(run, docstatus=1, doctypes=(SALE, PURCHASE, SHIPMENT, RECEIPT)):
		original = frappe.get_doc(doctype, name)
		if original.return_against:
			continue
		returns = [
			frappe.get_doc(doctype, return_name)
			for return_name in frappe.get_all(
				doctype, filters={"return_against": name, "docstatus": 1}, pluck="name"
			)
		]
		if not returns:
			continue
		sold, returned = (
			item_quantities(original.items),
			item_quantities(row for r in returns for row in r.items),
		)
		violations += [
			f"{doctype} {name}: returns take back {returned[item]} of {item}, more than {sold[item]}"
			for item in returned
			if returned[item] > sold[item]
		]
		violations += [f"{doctype} {name}: {problem}" for problem in excess_row_returns(original, returns)]
		value = sum((abs(as_decimal(r.grand_total)) for r in returns), Decimal(0))
		rows = len(original.items) + sum(len(r.items) for r in returns)
		if value > abs(as_decimal(original.grand_total)) + rows * currency_unit(original.get("currency")):
			violations.append(f"{doctype} {name}: returns of {value} exceed {original.grand_total}")
	return violations


def excess_row_returns(original, returns):
	"""Each return row links to the original row it takes back, and takes back at most that row's quantity."""
	link_field = RETURN_LINK_FIELDS[original.doctype]
	sold = {row.name: abs(as_decimal(row.stock_qty)) for row in original.items}
	returned = defaultdict(Decimal)
	problems = []
	for row in (row for return_document in returns for row in return_document.items):
		if row.get(link_field) not in sold:
			problems.append(f"{row.parent} row {row.idx} links to no row of it")
		returned[row.get(link_field)] += abs(as_decimal(row.stock_qty))
	return problems + [
		f"returns take back {quantity} of row {link}, more than {sold[link]}"
		for link, quantity in returned.items()
		if link in sold and quantity > sold[link]
	]


def item_quantities(rows):
	quantities = defaultdict(Decimal)
	for row in rows:
		quantities[row.item_code] += abs(as_decimal(row.stock_qty))
	return quantities


def stock_ledger_mismatches(run):
	"""Each stock ledger entry stores the running quantity and value of its item, batch and warehouse;
	neither goes below zero, and no quantity has no value."""
	violations = []
	balances = defaultdict(lambda: [Decimal(0), Decimal(0)])
	entries = frappe.get_all(
		SLE,
		filters={"item_code": ["in", [item.name for item in run.items]]},
		fields=[
			"name",
			"item_code",
			"warehouse",
			"batch_no",
			"actual_qty",
			"qty_after_transaction",
			"stock_value_difference",
			"stock_value",
			"voucher_no",
		],
		order_by="posting_datetime asc, name asc",
	)
	for entry in entries:
		balance = balances[entry.item_code, entry.warehouse, entry.batch_no or ""]
		balance[0] += as_decimal(entry.actual_qty)
		balance[1] += as_decimal(entry.stock_value_difference)
		where = f"{entry.voucher_no} ({entry.item_code} in {entry.warehouse})"
		if as_decimal(entry.qty_after_transaction) != balance[0]:
			violations.append(f"{where} stores {entry.qty_after_transaction} in stock, not {balance[0]}")
		if as_decimal(entry.stock_value) != balance[1]:
			violations.append(f"{where} stores a value of {entry.stock_value}, not {balance[1]}")
		if balance[0] < 0 or balance[1] < 0:
			violations.append(f"{where} takes stock to {balance[0]}, worth {balance[1]}")
		if not balance[0] and balance[1]:
			violations.append(f"{where} leaves a value of {balance[1]} with no stock")
	return violations


def stock_value_mismatches(run):
	"""The stock account holds the stock ledger's value, voucher by voucher."""
	values = defaultdict(Decimal)
	for entry in frappe.get_all(
		SLE,
		filters={"item_code": ["in", [item.name for item in run.items]]},
		fields=["voucher_type", "voucher_no", "stock_value_difference"],
	):
		values[entry.voucher_type, entry.voucher_no] += as_decimal(entry.stock_value_difference)
	for entry in frappe.get_all(
		GL, filters={"account": run.accounts.stock}, fields=["voucher_type", "voucher_no", "debit", "credit"]
	):
		values[entry.voucher_type, entry.voucher_no] -= as_decimal(entry.debit) - as_decimal(entry.credit)
	return [
		f"{doctype} {name} posts {-value} less to the stock account than its stock value"
		for (doctype, name), value in values.items()
		if value
	]


def realised_tax_mismatches(run):
	violations = []
	for doctype, name in documents(run, docstatus=1, doctypes=INVOICES):
		invoice = frappe.get_doc(doctype, name)
		realised = defaultdict(Decimal)
		for row in frappe.get_all(
			"Books Realised Tax",
			filters={"reference_doctype": doctype, "reference_name": name, "docstatus": 1},
			fields=["from_account", "amount"],
		):
			realised[row.from_account] += as_decimal(row.amount)
		for account, amount in realised.items():
			tax = sum(
				(
					rounded(abs(as_decimal(tax.tax_amount)) * as_decimal(invoice.conversion_rate))
					for tax in invoice.taxes
					if tax.account_head == account
				),
				Decimal(0),
			)
			if amount > tax:
				violations.append(f"{doctype} {name} realised {amount} of {account}, more than its {tax}")
			elif amount != tax and not as_decimal(invoice.outstanding_amount):
				violations.append(f"{doctype} {name} is paid but realised {amount} of its {tax} {account}")
	return violations


def unrounded_numbers(run):
	violations = []
	for doctype in (*DOCUMENTS, GL, SLE):
		for name in created(run, doctype, ["name"]):
			document = frappe.get_doc(doctype, name.name)
			for row in (document, *document.get_all_children()):
				violations += [f"{doctype} {document.name}: {problem}" for problem in unrounded_fields(row)]
	return violations


def unrounded_fields(row):
	skipped = UNROUNDED_FIELDS.get(row.doctype, set())
	problems = []
	for df in row.meta.get("fields", {"fieldtype": ("in", NUMBER_FIELDTYPES)}):
		value = row.get(df.fieldname)
		if df.is_virtual or df.fieldname in skipped or value is None:
			continue
		unit = Decimal(1).scaleb(-row.precision(df.fieldname))
		if as_decimal(value) != as_decimal(value).quantize(unit):
			problems.append(f"{row.doctype} row {row.idx} {df.fieldname} {value} has more than {unit}")
	return problems


def created(run, doctype, fields, **filters):
	"""The records of a doctype that a run created."""
	window = {"creation": ["between", [run.started, run.finished]]}
	return frappe.get_all(doctype, filters={**window, **filters}, fields=fields)


def documents(run, docstatus, doctypes=DOCUMENTS):
	"""The (doctype, name) of the documents a run made, with what they made on submit."""
	return [
		(doctype, row.name)
		for doctype in doctypes
		for row in created(run, doctype, ["name"], docstatus=docstatus)
	]


def net_debit(doctype, filters):
	rows = frappe.get_all(doctype, filters=filters, fields=["debit", "credit"])
	return sum((as_decimal(row.debit) - as_decimal(row.credit) for row in rows), Decimal(0))
