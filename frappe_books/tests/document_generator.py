"""A seeded generator of the documents users make, through the server's own APIs, for invariant tests."""

import random
from datetime import timedelta

import frappe
from frappe.model.base_document import get_controller
from frappe.utils import add_days, flt, get_datetime, now_datetime, nowdate

from frappe_books.accounting.invoice import get_payments_to_cancel
from frappe_books.accounting.payment import map_invoice_payment, payment_account_field
from frappe_books.accounting.returns import map_return
from frappe_books.inventory.invoice_transfer import (
	map_invoice_transfer,
	map_transfer_invoice,
	source_invoice_name,
)
from frappe_books.inventory.returns import map_transfer_return
from frappe_books.tests.accounting import (
	enable_features,
	make_account,
	make_customer,
	make_item,
	make_price_list,
	make_supplier,
	make_warehouse,
	posting_values,
	set_company_value,
	stock_quantity,
	unique_name,
)

SALE, PURCHASE = "Books Sales Invoice", "Books Purchase Invoice"
SHIPMENT, RECEIPT = "Books Delivery Note", "Books Purchase Receipt"
STORES = "Stores"
# Errors a user meets when cancelling in the wrong order; the cancel is then undone.
CANCEL_ERRORS = ("Cancel the returns", "Insufficient stock", "is linked with", "Cannot delete or cancel")


class DocumentGenerator:
	"""Make `steps` random documents for a seed, as users would, and keep their names."""

	def __init__(self, seed, steps=30):
		self.seed = seed
		self.random = random.Random(seed)
		self.steps = steps
		self.started = now_datetime()
		self.clock = get_datetime(add_days(nowdate(), -10)).replace(hour=8)
		self.documents = []
		self.set_up_masters()

	def run(self):
		actions = {
			self.sell: 5,
			self.buy: 5,
			self.pay: 4,
			self.return_invoice: 2,
			self.journal: 1,
			self.move_stock: 3,
			self.ship_or_receive: 2,
			self.transfer_invoice: 1,
			self.bill_transfer: 1,
			self.return_transfer: 1,
			self.cancel: 2,
		}
		for _step in range(self.steps):
			self.random.choices(list(actions), list(actions.values()))[0]()
		self.finished = now_datetime()
		return self

	# Masters

	def set_up_masters(self):
		enable_features()
		self.accounts = self.make_accounts()
		set_company_value(
			{
				"default_inventory_account": self.accounts.stock,
				"stock_received_but_not_billed": self.accounts.received,
				"default_expense_account": self.accounts.cogs,
				"stock_adjustment_account": self.accounts.adjustment,
				"default_discount_account": self.accounts.discount,
				"round_off_account": self.accounts.round_off,
				"write_off_account": self.accounts.write_off,
				"default_warehouse": STORES,
			}
		)
		frappe.db.set_single_value(
			"Books Defaults",
			{
				"sales_payment_account": self.accounts.cash,
				"purchase_payment_account": self.accounts.cash,
				"delivery_note_location": STORES,
				"purchase_receipt_location": STORES,
			},
		)
		self.warehouses = [STORES, make_warehouse("Shop").name]
		self.customers = [
			make_customer(self.accounts.receivable).name,
			make_customer(self.accounts.receivable, default_currency="USD").name,
		]
		self.suppliers = [
			make_supplier(self.accounts.payable).name,
			make_supplier(self.accounts.payable, default_currency="USD").name,
		]
		self.items = self.make_items()
		self.price_list = make_price_list(
			*((item.name, None, item.standard_rate) for item in self.items)
		).name
		self.templates = {doctype: self.make_templates(doctype) for doctype in (SALE, PURCHASE)}

	def make_accounts(self):
		def account(label, root_type="Asset", account_type=None):
			return make_account(label, root_type=root_type, account_type=account_type).name

		return frappe._dict(
			receivable=account("Receivable", account_type="Receivable"),
			payable=account("Payable", "Liability", "Payable"),
			income=account("Sales", "Income", "Income Account"),
			expense=account("Purchases", "Expense", "Expense Account"),
			stock=account("Stock", account_type="Stock"),
			received=account("Received Not Billed", "Liability"),
			cogs=account("COGS", "Expense", "Cost of Goods Sold"),
			adjustment=account("Stock Adjustment", "Expense", "Stock Adjustment"),
			discount=account("Discount", "Expense"),
			round_off=account("Round Off", "Expense"),
			write_off=account("Write Off", "Expense"),
			tax=account("GST", "Liability", "Tax"),
			realised_tax=account("GST Realised", "Liability", "Tax"),
			freight=account("Freight", "Expense", "Expense Account"),
			cash=account("Cash", account_type="Cash"),
		)

	def make_items(self):
		accounts = self.accounts
		plain_tax = self.item_tax(accounts.tax, 5)
		deferred_tax = self.item_tax(accounts.tax, 18, payment_account=accounts.realised_tax)
		gram = [{"uom": "Gram", "conversion_factor": 0.001}]
		items = [
			make_item(accounts.income, accounts.received, plain_tax, is_stock_item=1, standard_rate=120),
			make_item(
				accounts.income,
				accounts.received,
				deferred_tax,
				is_stock_item=1,
				stock_uom="Kg",
				uoms=gram,
				standard_rate=333.33,
			),
			make_item(accounts.income, accounts.expense, stock_uom="Hour", standard_rate=75.5),
			make_item(accounts.income, accounts.expense, deferred_tax, stock_uom="Hour", standard_rate=10),
		]
		return items

	@staticmethod
	def item_tax(account, rate, payment_account=None):
		row = {"tax_type": account, "tax_rate": rate, "payment_account": payment_account}
		values = {"doctype": "Books Item Tax Template", "title": unique_name("Tax"), "taxes": [row]}
		return frappe.get_doc(values).insert().name

	def make_templates(self, invoice_doctype):
		doctype = frappe.get_meta(invoice_doctype).get_field("taxes_and_charges").options
		accounts = self.accounts
		rows = (
			[
				{"charge_type": "On Net Total", "account_head": accounts.tax, "rate": 12},
				{"charge_type": "Actual", "account_head": accounts.freight, "tax_amount": 25},
			],
			[
				{"charge_type": "On Net Total", "account_head": accounts.tax, "rate": 5},
				{"charge_type": "On Previous Row Total", "account_head": accounts.freight, "rate": 1},
			],
		)
		return [
			frappe.get_doc({"doctype": doctype, "title": unique_name("Taxes"), "taxes": taxes}).insert().name
			for taxes in rows
		]

	# Documents

	def sell(self):
		self.make_invoice(SALE, self.random.choice(self.customers))

	def buy(self):
		self.make_invoice(PURCHASE, self.random.choice(self.suppliers))

	def make_invoice(self, doctype, party):
		controller = get_controller(doctype)
		use_price_list = doctype == SALE and self.chance(0.5)
		# Each item once: Books tracks returns by item, not by row, so a second row of an item at
		# another rate is returned at the first row's rate, more than it billed.
		items = self.random.sample(self.items, self.random.randint(1, 3))
		discount_after_tax = int(self.chance(0.2))
		# An actual charge shares out as a discount after tax does, so a partial return without it
		# takes back more per unit than was billed, which Books refuses.
		templates = self.templates[doctype][1:] if discount_after_tax else self.templates[doctype]
		invoice = frappe.get_doc(
			{
				"doctype": doctype,
				controller.party_field: party,
				**self.posting(),
				"items": [self.invoice_row(item, use_price_list) for item in items],
				"discount_after_tax": discount_after_tax,
				"taxes_and_charges": self.random.choice([None, *templates]),
				"make_auto_payment": int(self.chance(0.15)),
				"selling_price_list" if doctype == SALE else "buying_price_list": None,
			}
		)
		if use_price_list:
			invoice.selling_price_list = self.price_list
		if frappe.db.get_value(controller.party_type, party, "default_currency"):
			invoice.conversion_rate = round(self.random.uniform(70, 90), 4)
		invoice.make_auto_stock_transfer = int(self.chance(0.8) and self.has_stock_for(invoice))
		self.save(invoice, submit=self.chance(0.9))

	def invoice_row(self, item, use_price_list):
		row = {"item_code": item.name, **self.quantity(item)}
		rate = self.random.choice([item.standard_rate, round(self.random.uniform(1, 900), 2)])
		if row.get("uom") == "Gram":
			rate = round(rate / 1000, 4)
		if not use_price_list:
			row.update(price_list_rate=rate, is_manual_rate=1)
			if self.chance(0.15):
				row["discount_amount"] = round(rate * self.random.uniform(0, 0.3), 2)
		if self.chance(0.25):
			row["discount_percentage"] = self.random.choice([5, 10, 12.5, 33.333])
		return row

	def quantity(self, item):
		if item.stock_uom == "Unit":
			return {"qty": self.random.randint(1, 6)}
		if item.stock_uom == "Kg" and self.chance(0.4):
			return {"uom": "Gram", "qty": self.random.randint(50, 2500)}
		return {"qty": self.random.choice([0.25, 0.5, 1.2, 2.75, 3.333, 7])}

	def pay(self):
		party_type, party = self.random.choice(
			[("Books Customer", name) for name in self.customers]
			+ [("Books Supplier", name) for name in self.suppliers]
		)
		invoices = self.open_invoices(party)
		if not invoices or self.chance(0.1):
			return self.pay_in_advance(party_type, party)
		if self.chance(0.3):
			payment = map_invoice_payment(invoices[0].doctype, invoices[0].name)
			payment.update(self.posting(time=False))
			return self.save(payment)
		is_return = self.random.choice(invoices).is_return
		invoices = [invoice for invoice in invoices if invoice.is_return == is_return]
		chosen = self.random.sample(invoices, self.random.randint(1, min(3, len(invoices))))
		references = [
			{
				"reference_doctype": invoice.doctype,
				"reference_name": invoice.name,
				"allocated_amount": self.part_of(abs(invoice.outstanding_amount)),
			}
			for invoice in chosen
		]
		payment = self.new_payment(party_type, party, chosen[0], references)
		self.save(payment)

	def new_payment(self, party_type, party, invoice, references):
		receives = (invoice.doctype == SALE) != bool(invoice.is_return)
		payment_type = "Receive" if receives else "Pay"
		allocated = sum(row["allocated_amount"] for row in references)
		deductions = []
		if self.chance(0.2):
			deductions = [{"amount": round(self.random.uniform(0.01, min(5, allocated / 4)), 2)}]
		deducted = sum(row["amount"] for row in deductions)
		extra = round(self.random.uniform(1, 50), 2) if self.chance(0.2) else 0
		paid = allocated + extra + (-deducted if payment_type == "Receive" else deducted)
		return frappe.get_doc(
			{
				"doctype": "Books Payment Entry",
				"payment_type": payment_type,
				"party_type": party_type,
				"party": party,
				"mode_of_payment": "Cash",
				payment_account_field(payment_type): self.accounts.cash,
				"paid_amount": round(paid, 2),
				"references": references,
				"deductions": deductions,
				**self.posting(time=False),
			}
		)

	def pay_in_advance(self, party_type, party):
		payment_type = "Receive" if party_type == "Books Customer" else "Pay"
		payment = frappe.get_doc(
			{
				"doctype": "Books Payment Entry",
				"payment_type": payment_type,
				"party_type": party_type,
				"party": party,
				"mode_of_payment": "Cash",
				payment_account_field(payment_type): self.accounts.cash,
				"paid_amount": round(self.random.uniform(10, 500), 2),
				**self.posting(time=False),
			}
		)
		self.save(payment)

	def return_invoice(self):
		invoice = self.pick(self.submitted(SALE, PURCHASE, is_return=0, is_fully_returned=0))
		if not invoice:
			return
		credit_note = map_return(invoice.doctype, invoice.name)
		returned_before = frappe.db.exists(invoice.doctype, {"return_against": invoice.name, "docstatus": 1})
		if self.take_part(credit_note.items) or returned_before:
			# The mapped return gives back all actual charges, which only a whole return may do.
			for tax in credit_note.taxes:
				if tax.charge_type == "Actual":
					tax.tax_amount = 0
		credit_note.update(self.posting())
		credit_note.make_auto_payment = int(self.chance(0.2))
		credit_note.make_auto_stock_transfer = int(
			self.stock_moved(invoice) and self.has_stock_for(credit_note)
		)
		self.save(credit_note)

	def journal(self):
		accounts = self.accounts
		amount = round(self.random.uniform(5, 800), 2)
		customer = {"party_type": "Books Customer", "party": self.random.choice(self.customers)}
		supplier = {"party_type": "Books Supplier", "party": self.random.choice(self.suppliers)}
		debit, credit = self.random.choice(
			[
				({"account": accounts.expense}, {"account": accounts.cash}),
				({"account": accounts.receivable, **customer}, {"account": accounts.income}),
				({"account": accounts.cash}, {"account": accounts.receivable, **customer}),
				({"account": accounts.expense}, {"account": accounts.payable, **supplier}),
				({"account": accounts.payable, **supplier}, {"account": accounts.cash}),
			]
		)
		rows = [
			{**debit, "debit_in_account_currency": amount},
			{**credit, "credit_in_account_currency": amount},
		]
		values = {"doctype": "Books Journal Entry", "accounts": rows, **self.posting(time=False)}
		self.save(frappe.get_doc(values))

	def move_stock(self):
		purpose = self.random.choice(
			["Material Receipt", "Material Receipt", "Material Issue", "Material Transfer"]
		)
		item = self.random.choice(self.stock_items())
		if purpose == "Material Receipt":
			row = {
				"t_warehouse": self.random.choice(self.warehouses),
				"basic_rate": self.random.uniform(5, 400),
			}
			row = {**row, "basic_rate": round(row["basic_rate"], 2), **self.quantity(item)}
			# Some receipts are dated back, so later stock is valued again.
			posting = self.posting(backdate=self.chance(0.2))
		else:
			source = self.random.choice(self.warehouses)
			quantity = self.available_part(item, source)
			if not quantity:
				return
			row = {"s_warehouse": source, "qty": quantity}
			if purpose == "Material Transfer":
				row["t_warehouse"] = next(name for name in self.warehouses if name != source)
			posting = self.posting()
		values = {"doctype": "Books Stock Entry", "purpose": purpose, **posting}
		self.save(frappe.get_doc({**values, "items": [{"item_code": item.name, **row}]}))

	def ship_or_receive(self):
		doctype = self.random.choice([SHIPMENT, RECEIPT])
		item = self.random.choice(self.stock_items())
		row = {"item_code": item.name, "warehouse": STORES, "rate": round(self.random.uniform(5, 500), 2)}
		if doctype == SHIPMENT:
			row["qty"] = self.available_part(item, STORES)
			if not row["qty"]:
				return
		else:
			row.update(self.quantity(item))
		party = self.random.choice(self.customers if doctype == SHIPMENT else self.suppliers)
		party_field = get_controller(doctype).party_field
		values = {"doctype": doctype, party_field: party, "items": [row], **self.posting()}
		self.save(frappe.get_doc(values))

	def transfer_invoice(self):
		invoices = self.submitted(SALE, PURCHASE, is_return=0, make_auto_stock_transfer=0)
		invoice = self.pick([row for row in invoices if self.stock_left(row)])
		if not invoice:
			return
		transfer = map_invoice_transfer(invoice.doctype, invoice.name)
		self.take_part(transfer.items)
		transfer.update(self.posting())
		if invoice.doctype == PURCHASE or self.has_stock_for(transfer):
			self.save(transfer)

	def bill_transfer(self):
		transfers = self.submitted(
			SHIPMENT, RECEIPT, is_return=0, per_billed=["<", 100], per_returned=["<", 100]
		)
		transfer = self.pick(
			[row for row in transfers if not source_invoice_name(frappe.get_doc(row.doctype, row.name))]
		)
		if not transfer:
			return
		invoice = map_transfer_invoice(transfer.doctype, transfer.name)
		self.take_part(invoice.items)
		invoice.update(self.posting())
		self.save(invoice)

	def return_transfer(self):
		"""Return stock no invoice deals with: an invoice's return takes its own stock back."""
		transfers = self.submitted(SHIPMENT, RECEIPT, is_return=0, per_billed=0, per_returned=["<", 100])
		transfer = self.pick(
			[row for row in transfers if not source_invoice_name(frappe.get_doc(row.doctype, row.name))]
		)
		if not transfer:
			return
		return_transfer = map_transfer_return(transfer.doctype, transfer.name)
		self.take_part(return_transfer.items)
		return_transfer.update(self.posting())
		if transfer.doctype == SHIPMENT or self.has_stock_for(return_transfer):
			self.save(return_transfer)

	def cancel(self):
		document = self.pick(self.submitted(*dict.fromkeys(doctype for doctype, _name in self.documents)))
		if not document:
			return
		document = frappe.get_doc(document.doctype, document.name)
		frappe.db.savepoint("cancel")
		try:
			if document.doctype in (SALE, PURCHASE) and self.chance(0.5):
				document.cancel_with_linked_docs(get_payments_to_cancel(document.doctype, document.name))
			else:
				document.cancel()
		except frappe.ValidationError as error:
			if not any(text in str(error) for text in CANCEL_ERRORS):
				raise
			frappe.db.rollback(save_point="cancel")
			frappe.clear_messages()

	# Helpers

	def save(self, document, submit=True):
		document.insert()
		if submit:
			document.submit()
		self.documents.append((document.doctype, document.name))
		return document

	def posting(self, time=True, backdate=False):
		"""The next posting date and time; a backdated one falls before every document so far."""
		self.clock += timedelta(minutes=self.random.randint(5, 120))
		when = self.clock
		if backdate:
			when = get_datetime(add_days(nowdate(), -11)).replace(hour=self.random.randint(0, 23))
		values = posting_values(when)
		if not time:
			values.pop("posting_time")
		return values

	def chance(self, probability):
		return self.random.random() < probability

	def pick(self, rows):
		return self.random.choice(rows) if rows else None

	def part_of(self, amount):
		"""All of an amount, or a part of it, rounded to cents."""
		if self.chance(0.5):
			return amount
		return max(round(amount * self.random.uniform(0.1, 0.9), 2), 0.01)

	def take_part(self, rows):
		"""Keep some of a mapped document's rows, each with all or part of its quantity; return whether
		any was left out."""
		kept = [row for row in rows if self.chance(0.7)] or rows[:1]
		partial = len(kept) < len(rows)
		for row in kept:
			quantity = abs(flt(row.qty))
			if self.chance(0.5):
				part = quantity * self.random.uniform(0.2, 1)
				whole = row.uom in ("Unit", "Gram")
				part = max(int(part), 1) if whole else max(round(part, 3), 0.001)
				partial = partial or part < quantity
				quantity = part
			row.qty = quantity if flt(row.qty) > 0 else -quantity
			row.stock_qty = None
		rows[:] = kept
		return partial

	def stock_items(self):
		return [item for item in self.items if item.is_stock_item]

	def available_part(self, item, warehouse):
		"""A quantity of the item that the warehouse has, in the item's unit, or 0."""
		available = stock_quantity(item.name, warehouse)
		if available <= 0:
			return 0
		if item.stock_uom == "Unit":
			return self.random.randint(1, int(available)) if available >= 1 else 0
		return round(available * self.random.uniform(0.1, 1), 3) or 0

	def has_stock_for(self, document):
		"""Whether the stock rows of a sale or purchase return find their stock in Stores."""
		takes_out = (document.doctype in (SALE, SHIPMENT)) != bool(document.get("return_against"))
		if not takes_out:
			return True
		stock_items = {item.name: item for item in self.stock_items()}
		needed = {}
		for row in document.items:
			if row.item_code in stock_items:
				factor = flt(row.conversion_factor) or (0.001 if row.uom == "Gram" else 1)
				needed[row.item_code] = needed.get(row.item_code, 0) + abs(flt(row.qty)) * factor
		return all(stock_quantity(item, STORES) >= quantity for item, quantity in needed.items())

	def stock_moved(self, invoice):
		"""Whether all of an invoice's stock was transferred, so its return can take stock back."""
		document = frappe.get_doc(invoice.doctype, invoice.name)
		if document.doctype == SALE:
			return not document.stock_not_transferred
		return document.per_received == 100

	def stock_left(self, invoice):
		document = frappe.get_doc(invoice.doctype, invoice.name)
		if document.doctype == SALE:
			return bool(document.stock_not_transferred)
		return document.per_received < 100

	def open_invoices(self, party):
		invoices = self.submitted(SALE, PURCHASE, outstanding_amount=["!=", 0])
		return [invoice for invoice in invoices if invoice.party == party]

	def submitted(self, *doctypes, **filters):
		"""This generator's submitted documents of the doctypes that match the filters."""
		rows = []
		for doctype in doctypes:
			names = [name for row_doctype, name in self.documents if row_doctype == doctype]
			if not names:
				continue
			fields = ["name", *filters]
			if doctype in (SALE, PURCHASE):
				fields += [
					f"{get_controller(doctype).party_field} as party",
					"is_return",
					"outstanding_amount",
				]
			for row in frappe.get_all(
				doctype,
				filters={"name": ["in", names], "docstatus": 1, **filters},
				fields=list(dict.fromkeys(fields)),
				order_by="creation asc",
			):
				rows.append(frappe._dict(row, doctype=doctype))
		return rows
