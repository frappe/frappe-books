"""A seeded generator of the documents users make, through the server's own APIs, for invariant tests."""

import random
from datetime import timedelta
from unittest.mock import patch

import frappe
from frappe.utils import add_days, flt, get_datetime, now_datetime, nowdate

from frappe_books.accounting.invoice import get_payments_to_cancel
from frappe_books.accounting.payment import map_invoice_payment, payment_type_for
from frappe_books.accounting.returns import map_return
from frappe_books.inventory.invoice_transfer import map_invoice_transfer, map_transfer_invoice
from frappe_books.inventory.returns import (
	batch_quantities,
	map_transfer_return,
	remaining_quantities,
	returned_rows,
)
from frappe_books.tests.accounting import (
	enable_features,
	make_account,
	make_item,
	make_party,
	stock_quantity,
	unique_name,
)

SALE, PURCHASE = "Books Sales Invoice", "Books Purchase Invoice"
SHIPMENT, RECEIPT = "Books Shipment", "Books Purchase Receipt"
PAYMENT, JOURNAL, MOVEMENT = "Books Payment", "Books Journal Entry", "Books Stock Movement"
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
		# Invoices in another currency, typed or mapped, take a seeded exchange rate, not one from the web.
		with patch("frappe_books.accounting.invoice.exchange_rate", side_effect=self.exchange_rate):
			for _step in range(self.steps):
				self.random.choices(list(actions), list(actions.values()))[0]()
		self.finished = now_datetime()
		return self

	# Masters

	def set_up_masters(self):
		enable_features()
		accounts = self.accounts = self.make_accounts()
		frappe.db.set_single_value(
			"Books Accounting Settings",
			{
				"enable_partial_payment": 1,
				"enable_price_list": 1,
				"discount_account": accounts.discount,
				"round_off_account": accounts.round_off,
				"write_off_account": accounts.write_off,
			},
		)
		frappe.db.set_single_value(
			"Books Inventory Settings",
			{
				"default_location": STORES,
				"stock_in_hand": accounts.stock,
				"stock_received_but_not_billed": accounts.received,
				"cost_of_goods_sold": accounts.cogs,
				"stock_adjustment": accounts.adjustment,
			},
		)
		frappe.db.set_single_value(
			"Books Defaults",
			{
				"sales_payment_account": accounts.cash,
				"purchase_payment_account": accounts.cash,
				"shipment_location": STORES,
				"purchase_receipt_location": STORES,
			},
		)
		shop = frappe.get_doc({"doctype": "Books Location", "name": unique_name("Shop")}).insert()
		self.locations = [STORES, shop.name]
		self.customers = [
			make_party(accounts.receivable).name,
			make_party(accounts.receivable, currency="USD").name,
		]
		self.suppliers = [
			make_party(accounts.payable, role="Supplier").name,
			make_party(accounts.payable, role="Supplier", currency="USD").name,
		]
		self.items = self.make_items()
		self.price_list = self.make_price_list()

	def make_accounts(self):
		def account(label, root_type="Asset", account_type=None):
			return make_account(label, root_type=root_type, account_type=account_type).name

		return frappe._dict(
			receivable=account("Receivable", account_type="Receivable"),
			payable=account("Payable", "Liability", "Payable"),
			income=account("Sales", "Income", "Income Account"),
			expense=account("Purchases", "Expense", "Expense Account"),
			stock=account("Stock", account_type="Stock"),
			received=account("Received Not Billed", "Liability", "Stock Received But Not Billed"),
			cogs=account("COGS", "Expense", "Cost of Goods Sold"),
			adjustment=account("Stock Adjustment", "Expense", "Stock Adjustment"),
			discount=account("Discount", "Expense"),
			round_off=account("Round Off", "Expense", "Round Off"),
			write_off=account("Write Off", "Expense"),
			tax=account("GST", "Liability", "Tax"),
			realised_tax=account("GST Realised", "Liability", "Tax"),
			cash=account("Cash", account_type="Cash"),
		)

	def make_items(self):
		accounts = self.accounts
		plain_tax = self.item_tax(accounts.tax, 5)
		deferred_tax = self.item_tax(accounts.tax, 18, payment_account=accounts.realised_tax)
		grams = [{"uom": "Gram", "conversion_factor": 0.001}]
		return [
			make_item(accounts.income, accounts.received, plain_tax, track_item=1, rate=120),
			make_item(
				accounts.income,
				accounts.received,
				deferred_tax,
				track_item=1,
				unit="Kg",
				uom_conversions=grams,
				rate=333.33,
			),
			make_item(accounts.income, accounts.expense, unit="Hour", rate=75.5),
			make_item(accounts.income, accounts.expense, deferred_tax, unit="Hour", rate=10),
		]

	@staticmethod
	def item_tax(account, rate, payment_account=None):
		row = {"account": account, "rate": rate, "payment_account": payment_account}
		return (
			frappe.get_doc({"doctype": "Books Tax", "name": unique_name("Tax"), "details": [row]})
			.insert()
			.name
		)

	def make_price_list(self):
		rows = [{"item": item.name, "unit": item.unit, "rate": item.rate} for item in self.items]
		values = {"name": unique_name("Price List"), "is_enabled": 1, "is_sales": 1, "price_list_item": rows}
		return frappe.get_doc({"doctype": "Books Price List", **values}).insert().name

	# Documents

	def sell(self):
		self.make_invoice(SALE, self.random.choice(self.customers))

	def buy(self):
		self.make_invoice(PURCHASE, self.random.choice(self.suppliers))

	def make_invoice(self, doctype, party):
		use_price_list = doctype == SALE and self.chance(0.5)
		# Each item once: Books tracks returns by item, not by row, so a second row of an item at
		# another rate is returned at the higher row's rate, more than it billed.
		items = self.random.sample(self.items, self.random.randint(1, 3))
		invoice = frappe.get_doc(
			{
				"doctype": doctype,
				"party": party,
				"date": self.posting(),
				"items": [self.invoice_row(item, use_price_list) for item in items],
				"discount_after_tax": int(self.chance(0.2)),
				"make_auto_payment": int(self.chance(0.15)),
				"price_list": self.price_list if use_price_list else None,
			}
		)
		invoice.make_auto_stock_transfer = int(self.chance(0.8) and self.has_stock_for(invoice))
		self.save(invoice, submit=self.chance(0.9))

	def invoice_row(self, item, use_price_list):
		row = {"item": item.name, **self.quantity(item)}
		if not use_price_list:
			rate = self.random.choice([item.rate, round(self.random.uniform(1, 900), 2)])
			row.update(rate=rate, is_manual_rate=1)
			if self.chance(0.15):
				discount = rate * stock_qty(frappe._dict(row)) * self.random.uniform(0, 0.3)
				row.update(set_item_discount_amount=1, item_discount_amount=round(discount, 2))
				return row
		if self.chance(0.25):
			row["item_discount_percent"] = self.random.choice([5, 10, 12.5, 33.333])
		return row

	def quantity(self, item):
		"""A quantity in the item's unit, or in grams for an item kept in kilograms."""
		if item.unit == "Unit":
			return {"quantity": self.random.randint(1, 6)}
		if item.unit == "Kg" and self.chance(0.4):
			return {"transfer_unit": "Gram", "transfer_quantity": self.random.randint(50, 2500)}
		return {"quantity": self.random.choice([0.25, 0.5, 1.2, 2.75, 3.333, 7])}

	def pay(self):
		party = self.random.choice(self.customers + self.suppliers)
		invoices = self.open_invoices(party)
		if not invoices or self.chance(0.1):
			return self.pay_in_advance(party)
		if self.chance(0.3):
			payment = map_invoice_payment(invoices[0].doctype, invoices[0].name)
			payment.date = self.posting()
			return self.save(payment)
		is_return = bool(self.random.choice(invoices).return_against)
		invoices = [invoice for invoice in invoices if bool(invoice.return_against) == is_return]
		chosen = self.random.sample(invoices, self.random.randint(1, min(3, len(invoices))))
		references = [
			{
				"reference_type": invoice.doctype,
				"reference_name": invoice.name,
				"amount": self.part_of(abs(flt(invoice.outstanding_amount))),
			}
			for invoice in chosen
		]
		self.save(self.new_payment(party, chosen[0], references))

	def new_payment(self, party, invoice, references):
		"""A payment of the references, sometimes with more than they take and a write-off."""
		allocated = sum(row["amount"] for row in references)
		extra = round(self.random.uniform(1, 50), 2) if self.chance(0.2) else 0
		amount = round(allocated + extra, 2)
		writeoff = round(self.random.uniform(0.01, min(5, amount / 4)), 2) if self.chance(0.2) else 0
		payment_type = payment_type_for(invoice.doctype, bool(invoice.return_against))
		return self.payment(party, payment_type, amount, writeoff=writeoff, payment_references=references)

	def pay_in_advance(self, party):
		payment_type = "Receive" if party in self.customers else "Pay"
		self.save(self.payment(party, payment_type, round(self.random.uniform(10, 500), 2)))

	def payment(self, party, payment_type, amount, **values):
		return frappe.get_doc(
			{
				"doctype": PAYMENT,
				"party": party,
				"payment_type": payment_type,
				"payment_method": "Cash",
				"payment_account": self.accounts.cash,
				"amount": amount,
				"date": self.posting(),
				**values,
			}
		)

	def return_invoice(self):
		invoice = self.pick(
			self.submitted(SALE, PURCHASE, return_against=["is", "not set"], is_fully_returned=0)
		)
		if not invoice:
			return
		credit_note = map_return(invoice.doctype, invoice.name)
		self.take_part(credit_note.items)
		credit_note.date = self.posting()
		credit_note.make_auto_payment = int(self.chance(0.2))
		credit_note.make_auto_stock_transfer = int(
			not flt(invoice.stock_not_transferred) and self.has_stock_for(credit_note)
		)
		self.save(credit_note)

	def journal(self):
		accounts = self.accounts
		amount = round(self.random.uniform(5, 800), 2)
		debit, credit = self.random.choice(
			[
				(accounts.expense, accounts.cash),
				(accounts.cash, accounts.income),
				(accounts.expense, accounts.write_off),
			]
		)
		rows = [{"account": debit, "debit": amount}, {"account": credit, "credit": amount}]
		values = {"doctype": JOURNAL, "entry_type": "Journal Entry", "accounts": rows}
		self.save(frappe.get_doc({**values, "posting_date": self.posting().date()}))

	def move_stock(self):
		movement_type = self.random.choice(
			["MaterialReceipt", "MaterialReceipt", "MaterialIssue", "MaterialTransfer"]
		)
		item = self.random.choice(self.stock_items())
		if movement_type == "MaterialReceipt":
			row = {"to_location": self.random.choice(self.locations), **self.quantity(item)}
			row["rate"] = round(self.random.uniform(5, 400), 2)
			# Some receipts are dated back, so later stock is valued again.
			date = self.posting(backdate=self.chance(0.2))
		else:
			source = self.random.choice(self.locations)
			quantity = self.available_part(item, source)
			if not quantity:
				return
			row = {"from_location": source, "quantity": quantity}
			if movement_type == "MaterialTransfer":
				row["to_location"] = next(name for name in self.locations if name != source)
			date = self.posting()
		values = {"doctype": MOVEMENT, "movement_type": movement_type, "date": date}
		self.save(frappe.get_doc({**values, "items": [{"item": item.name, **row}]}))

	def ship_or_receive(self):
		doctype = self.random.choice([SHIPMENT, RECEIPT])
		item = self.random.choice(self.stock_items())
		row = {"item": item.name, "location": STORES, "rate": round(self.random.uniform(5, 500), 2)}
		if doctype == SHIPMENT:
			row["quantity"] = self.available_part(item, STORES)
			if not row["quantity"]:
				return
		else:
			row.update(self.quantity(item))
		party = self.random.choice(self.customers if doctype == SHIPMENT else self.suppliers)
		values = {"doctype": doctype, "party": party, "items": [row], "date": self.posting()}
		self.save(frappe.get_doc(values))

	def transfer_invoice(self):
		invoices = self.submitted(
			SALE,
			PURCHASE,
			return_against=["is", "not set"],
			make_auto_stock_transfer=0,
			stock_not_transferred=[">", 0],
		)
		invoice = self.pick(invoices)
		if not invoice:
			return
		transfer = map_invoice_transfer(invoice.doctype, invoice.name)
		self.take_part(transfer.items)
		transfer.date = self.posting()
		if invoice.doctype == PURCHASE or self.has_stock_for(transfer):
			self.save(transfer)

	def bill_transfer(self):
		transfer = self.pick(self.own_transfers(is_fully_billed=0))
		if not transfer:
			return
		invoice = map_transfer_invoice(transfer.doctype, transfer.name)
		self.take_part(invoice.items)
		invoice.date = self.posting()
		invoice.make_auto_payment = int(self.chance(0.15))
		self.save(invoice)

	def return_transfer(self):
		"""Return stock no invoice deals with: an invoice's return takes its own stock back."""
		transfers = [row for row in self.own_transfers() if not self.is_billed(row) and self.returnable(row)]
		transfer = self.pick(transfers)
		if not transfer:
			return
		return_transfer = map_transfer_return(transfer.doctype, transfer.name)
		self.take_part(return_transfer.items)
		return_transfer.date = self.posting()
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

	def posting(self, backdate=False):
		"""The next posting time; a backdated one falls before every document so far."""
		self.clock += timedelta(minutes=self.random.randint(5, 120))
		if backdate:
			return get_datetime(add_days(nowdate(), -11)).replace(hour=self.random.randint(0, 23))
		return self.clock

	def exchange_rate(self, *_args):
		return round(self.random.uniform(70, 90), 4)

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
		"""Keep some of a mapped document's rows, each with all or part of its stock quantity."""
		kept = [row for row in rows if self.chance(0.7)] or rows[:1]
		for row in kept:
			quantity = abs(flt(row.quantity))
			if self.chance(0.5):
				part = quantity * self.random.uniform(0.2, 1)
				quantity = max(int(part), 1) if row.unit == "Unit" else max(round(part, 3), 0.001)
			row.quantity = quantity if flt(row.quantity) > 0 else -quantity
			row.transfer_quantity = None
		rows[:] = kept

	def stock_items(self):
		return [item for item in self.items if item.track_item]

	def available_part(self, item, location):
		"""A quantity of the item that the location has, in the item's unit, or 0."""
		available = stock_quantity(item.name, location)
		if available <= 0:
			return 0
		if item.unit == "Unit":
			return self.random.randint(1, int(available)) if available >= 1 else 0
		return round(available * self.random.uniform(0.1, 1), 3) or 0

	def has_stock_for(self, document):
		"""Whether the stock rows of a sale or purchase return find their stock in Stores."""
		takes_out = (document.doctype in (SALE, SHIPMENT)) != bool(document.get("return_against"))
		if not takes_out:
			return True
		stock_items = {item.name for item in self.stock_items()}
		needed = {}
		for row in document.items:
			if row.item in stock_items:
				needed[row.item] = needed.get(row.item, 0) + abs(stock_qty(row))
		return all(stock_quantity(item, STORES) >= quantity for item, quantity in needed.items())

	def open_invoices(self, party):
		return self.submitted(SALE, PURCHASE, party=party, outstanding_amount=["!=", 0])

	def own_transfers(self, **filters):
		"""Submitted shipments and receipts made on their own, not from an invoice or as a return."""
		return self.submitted(
			SHIPMENT, RECEIPT, return_against=["is", "not set"], back_reference=["is", "not set"], **filters
		)

	def is_billed(self, transfer):
		invoice_doctype = SALE if transfer.doctype == SHIPMENT else PURCHASE
		return frappe.db.exists(invoice_doctype, {"back_reference": transfer.name, "docstatus": 1})

	def returnable(self, transfer):
		document = frappe.get_doc(transfer.doctype, transfer.name)
		left = remaining_quantities(batch_quantities(document.items), returned_rows(document))
		return any(quantity > 0 for quantity in left.values())

	def submitted(self, *doctypes, **filters):
		"""This generator's submitted documents of the doctypes that match the filters."""
		rows = []
		for doctype in doctypes:
			names = [name for row_doctype, name in self.documents if row_doctype == doctype]
			if not names:
				continue
			fields = ["name"]
			if doctype in (SALE, PURCHASE):
				fields += ["return_against", "outstanding_amount", "stock_not_transferred"]
			for row in frappe.get_all(
				doctype,
				filters={"name": ["in", names], "docstatus": 1, **filters},
				fields=fields,
				order_by="creation asc",
			):
				rows.append(frappe._dict(row, doctype=doctype))
		return rows


def stock_qty(row):
	"""A row's quantity in its item's stock unit, before a save fills it from a quantity in grams."""
	if row.get("quantity"):
		return flt(row.quantity)
	return flt(row.transfer_quantity) * (0.001 if row.get("transfer_unit") == "Gram" else 1)
