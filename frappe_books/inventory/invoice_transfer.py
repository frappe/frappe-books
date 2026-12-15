from collections import defaultdict

import frappe
from frappe import _
from frappe.model.mapper import get_mapped_doc
from frappe.utils import cstr, flt

from frappe_books.accounting.money import (
	as_decimal,
	company_currency,
	currency_unit,
	in_invoice_currency,
	rounded,
)
from frappe_books.commerce.pos import pos_profile
from frappe_books.company import company_value
from frappe_books.inventory.serial_numbers import (
	format_serial_numbers,
	parse_serial_numbers,
	serial_numbers_in,
)
from frappe_books.inventory.stock import (
	SOURCE_LINK_FIELDS,
	format_quantity,
	remaining_quantities,
	validate_moved_quantities,
)
from frappe_books.inventory.units import validate_source_unit
from frappe_books.returns import (
	RETURN_LINK_FIELDS,
	kept_quantities,
	returned_rows,
	unreturned_quantities,
	untaken_quantities,
)
from frappe_books.status import store_status

# Fields an invoice and its transfer do not share when one is mapped from the other.
UNSHARED_FIELDS = ["posting_date", "posting_time", "naming_series", "terms", "is_return", "return_against"]
# Each invoice's transfer doctype, and the row fields that link a row to the transfer row it bills.
TRANSFER_DOCTYPES = {
	"Books Sales Invoice": "Books Delivery Note",
	"Books Purchase Invoice": "Books Purchase Receipt",
}
TRANSFER_INVOICES = {transfer: invoice for invoice, transfer in TRANSFER_DOCTYPES.items()}
ROW_LINK_FIELDS = {
	"Books Sales Invoice": ("delivery_note", "dn_detail"),
	"Books Purchase Invoice": ("purchase_receipt", "pr_detail"),
}


def source_rows(document) -> tuple[str | None, dict]:
	"""Return the row field that links the document's rows to the original, transfer or invoice they were made
	from, and that document's rows by name."""
	field, doctype, name = _source_link(document)
	if not name:
		return field, {}
	rows = frappe.get_all(
		_items_doctype(doctype),
		filters={"parenttype": doctype, "parent": name},
		fields=["name", "item_code", "uom", "conversion_factor"],
	)
	return field, {row.name: row for row in rows}


def _source_link(document):
	"""The row field, doctype and name of the original, transfer or invoice the document was made from."""
	if document.get("return_against"):
		return RETURN_LINK_FIELDS[document.doctype], document.doctype, document.return_against
	if document.doctype in ROW_LINK_FIELDS:
		name = _billed_transfer_name(document.doctype, document.items)
		return ROW_LINK_FIELDS[document.doctype][1], TRANSFER_DOCTYPES[document.doctype], name
	if document.doctype in SOURCE_LINK_FIELDS:
		name = source_invoice_name(document)
		return SOURCE_LINK_FIELDS[document.doctype][1], TRANSFER_INVOICES[document.doctype], name
	return None, None, None


def default_location(invoice) -> str | None:
	"""Return the POS inventory of a POS sale, else the Books Defaults transfer location."""
	if _is_pos_sale(invoice) and (location := _pos_location()):
		return location
	return frappe.db.get_single_value("Books Defaults", _location_field(invoice))


def validate_invoice(invoice):
	"""Stop an invoice and the others made from its transfer from billing more than the transfer kept."""
	_validate_link_pairs(invoice, ROW_LINK_FIELDS[invoice.doctype])
	transfer = billed_transfer(invoice, for_update=True)
	if not transfer:
		return
	_validate_billable(transfer)
	_validate_matches_source(invoice, transfer, ROW_LINK_FIELDS[invoice.doctype])
	validate_moved_quantities(
		transfer,
		_billing_rows(transfer, [*_billed_rows(transfer, for_update=True), *invoice.items]),
		_("Invoices of {0} exceed the quantity of {1} in {2}."),
		moved=kept_quantities(transfer, for_update=True),
	)


def on_invoice_submit(invoice):
	"""Update the transfer the invoice bills, then transfer its stock or store what it has left to transfer."""
	_update_billed_status(invoice)
	# Submitting the automatic transfer stores what the invoice has left to transfer.
	if not _create_auto_transfer(invoice):
		_store_pending_quantities(invoice)


def before_invoice_cancel(invoice):
	"""Cancel the transfers made automatically from the invoice; others made from it must be cancelled first.

	They are read with a lock, to see one submitted while the cancel waited for the invoice's lock.
	"""
	doctype = TRANSFER_DOCTYPES[invoice.doctype]
	names = _source_transfers(invoice, 1, for_update=True)
	if names and not invoice.get("make_auto_stock_transfer"):
		frappe.throw(
			_("Cancel the stock transfers of {0} first: {1}.").format(invoice.name, ", ".join(names)),
			frappe.LinkExistsError,
		)
	for name in names:
		transfer = frappe.get_doc(doctype, name)
		transfer.ignore_linked_doctypes = (invoice.doctype,)
		transfer.cancel()


def on_invoice_cancel(invoice):
	"""Update the transfer the invoice billed."""
	_update_billed_status(invoice)


def delete_cancelled_transfers(invoice):
	"""Delete the cancelled transfers made from the invoice, with the user's rights."""
	doctype = TRANSFER_DOCTYPES[invoice.doctype]
	for name in _source_transfers(invoice, 2):
		frappe.delete_doc(doctype, name)


def validate_transfer(transfer):
	"""Lock the transfer's invoice, which must be submitted, and stop the transfer from moving more of an invoice
	row than the row has left to transfer."""
	_validate_link_pairs(transfer, SOURCE_LINK_FIELDS[transfer.doctype])
	invoice = _locked_source_invoice(transfer)
	if not invoice:
		return
	_validate_matches_source(transfer, invoice, SOURCE_LINK_FIELDS[transfer.doctype])
	items = {row.name: row.item_code for row in invoice.items}
	left = pending_quantities(invoice, exclude=transfer.name, for_update=True)
	detail_field = SOURCE_LINK_FIELDS[transfer.doctype][1]
	requested = defaultdict(as_decimal)
	for row in transfer.items:
		requested[row.get(detail_field)] += abs(as_decimal(row.stock_qty))
	for detail, quantity in requested.items():
		if detail in left and quantity > left[detail]:
			frappe.throw(
				_("Invoice {0} has only {1} of {2} left to transfer.").format(
					invoice.name, format_quantity(left[detail]), items[detail]
				)
			)


def _validate_link_pairs(document, link_fields):
	"""A row linked to a source row also names its document."""
	link_field, detail_field = link_fields
	for row in document.items:
		if row.get(detail_field) and not row.get(link_field):
			frappe.throw(
				_("Row #{0}: Set {1} for {2}.").format(
					row.idx, _(row.meta.get_label(link_field)), row.item_code
				)
			)


def _validate_matches_source(document, source, link_fields):
	"""A document made from another is for its party, and each linked row is a row of the source, with its item,
	unit and conversion factor, as ERPNext compares them; a row linked to neither is another line."""
	if document.party != source.party:
		frappe.throw(_("A document made from {0} must use its party.").format(source.name))
	link_field, detail_field = link_fields
	source_rows = {row.name: row for row in source.items}
	for row in document.items:
		if not (row.get(link_field) or row.get(detail_field)):
			continue
		source_row = source_rows.get(row.get(detail_field))
		if row.get(link_field) != source.name or not source_row:
			frappe.throw(_("Row #{0}: {1} is not in {2}.").format(row.idx, row.item_code, source.name))
		validate_source_unit(row, source_row, source.name)
	_validate_same_rates(document, source, detail_field)


def _validate_same_rates(document, source, detail_field):
	"""A purchase row linked to another keeps what it copied, so what one leaves in stock received but not billed
	the other clears: a bill of a receipt its rate, a receipt of an invoice its posted amount. Rounding to each
	currency may part them by a unit of each. A return is valued by its original, and a bill in another currency
	may bill a receipt at a later exchange rate."""
	invoice = document if document.doctype in TRANSFER_DOCTYPES else source
	if not invoice.is_purchase or document.get("return_against"):
		return
	billing = invoice is document
	if billing and invoice.currency != company_currency():
		return
	gross = not billing and invoice.posts_rows_gross()
	tolerance = currency_unit() + currency_unit(invoice.currency) * as_decimal(invoice.conversion_rate or 1)
	source_rows = {row.name: row for row in source.items}
	for row in document.items:
		source_row = source_rows.get(row.get(detail_field))
		if not source_row:
			continue
		invoice_row, transfer_row = (row, source_row) if billing else (source_row, row)
		gap = abs(_invoice_stock_rate(invoice, invoice_row, billing, gross) - _stock_rate(transfer_row))
		if gap * abs(as_decimal(row.stock_qty)) > tolerance:
			frappe.throw(
				_("Row #{0}: {1} must keep the rate of its row in {2}.").format(
					row.idx, row.item_code, source.name
				)
			)


def _invoice_stock_rate(invoice, row, billing, gross):
	"""The invoice row's rate per stock unit in the company currency, as its linked row copied it."""
	if billing:
		return _stock_rate(row)
	quantity = abs(as_decimal(row.stock_qty))
	posted = abs(invoice.posted_amount(row, gross)) * as_decimal(invoice.conversion_rate or 1)
	return posted / quantity if quantity else 0


def _stock_rate(row):
	return as_decimal(row.rate) / as_decimal(row.conversion_factor or 1)


def received_values(invoice) -> dict:
	"""The company-currency value each row of a purchase invoice in another currency was received at: what
	the receipt row it bills put in stock received but not billed for its quantity. A return's rows take
	their original's where it posted its exchange difference apart, so each pair clears."""
	if not invoice.is_purchase or invoice.currency == company_currency():
		return {}
	receipt_rows = _received_rows(invoice)
	if not receipt_rows:
		return {}
	rates = frappe.get_all(
		"Books Purchase Receipt Item",
		filters={"name": ["in", sorted(set(receipt_rows.values()))]},
		fields=["name", "stock_uom_rate"],
	)
	rates = {rate.name: as_decimal(rate.stock_uom_rate) for rate in rates}
	return {
		row.name: rates[receipt_rows[row.name]] * as_decimal(row.stock_qty)
		for row in invoice.items
		if receipt_rows.get(row.name) in rates
	}


def _received_rows(invoice) -> dict:
	"""Map each invoice row to the receipt row it bills, or a return's row to the one its original row billed."""
	if not invoice.get("return_against"):
		return {row.name: row.pr_detail for row in invoice.items if row.pr_detail}
	if not _posted_exchange_apart(invoice.doctype, invoice.return_against):
		return {}
	originals = {row.name: row.purchase_invoice_item for row in invoice.items if row.purchase_invoice_item}
	billed = frappe.get_all(
		"Books Purchase Invoice Item",
		filters={"name": ["in", sorted(set(originals.values()))], "pr_detail": ["is", "set"]},
		fields=["name", "pr_detail"],
	)
	billed = {row.name: row.pr_detail for row in billed}
	return {name: billed[original] for name, original in originals.items() if original in billed}


def _posted_exchange_apart(doctype, name):
	"""Whether the submitted invoice posted its exchange difference apart; one posted before invoices did kept it
	in stock received but not billed."""
	filters = {
		"voucher_type": doctype,
		"voucher_no": name,
		"account": company_value("exchange_gain_loss_account"),
	}
	return frappe.db.exists("Books GL Entry", filters)


def update_invoice_balance(transfer):
	"""Store what the transfer's invoice still has to transfer after a submit or cancel."""
	invoice = _source_invoice(transfer)
	if invoice:
		_store_pending_quantities(invoice)


def map_invoice_transfer(invoice_doctype, invoice_name):
	"""Return an unsaved Delivery Note or Purchase Receipt of what a submitted invoice has not transferred."""
	return get_mapped_doc(
		invoice_doctype,
		invoice_name,
		{
			invoice_doctype: {
				"doctype": TRANSFER_DOCTYPES[invoice_doctype],
				"validation": {"docstatus": ["=", 1]},
				"field_no_map": UNSHARED_FIELDS,
			},
		},
		postprocess=_transfer_pending_stock,
	)


def map_transfer_invoice(transfer_doctype, transfer_name):
	"""Return an unsaved invoice that bills a submitted shipment or purchase receipt, row by row."""
	invoice_doctype = TRANSFER_INVOICES[transfer_doctype]
	link_field, detail_field = ROW_LINK_FIELDS[invoice_doctype]
	return get_mapped_doc(
		transfer_doctype,
		transfer_name,
		{
			transfer_doctype: {
				"doctype": invoice_doctype,
				"validation": {"docstatus": ["=", 1]},
				"field_no_map": UNSHARED_FIELDS,
			},
			_items_doctype(transfer_doctype): {
				"doctype": _items_doctype(invoice_doctype),
				"field_map": {"parent": link_field, "name": detail_field},
				# The invoice prices its rows from their price list rate; `_bill_transfer` sets it.
				"field_no_map": [
					"rate",
					"amount",
					"stock_uom_rate",
					"discount_amount",
					"discount_percentage",
				],
			},
		},
		postprocess=_bill_transfer,
	)


def pending_quantities(invoice, exclude=None, *, for_update=False):
	"""Return each tracked invoice row's stock quantity that no submitted transfer has moved yet."""
	moved = _moved_quantities(invoice, exclude, for_update)
	tracked = set(
		frappe.get_all(
			"Books Item",
			filters={"name": ["in", sorted({row.item_code for row in invoice.items})], "is_stock_item": 1},
			pluck="name",
		)
	)
	pending = {}
	for row in invoice.items:
		if row.item_code not in tracked:
			continue
		pending[row.name] = max(abs(as_decimal(row.stock_qty)) - moved[row.name], 0)
	return pending


def rows_to_move(invoice, as_user=False):
	"""Return a draft invoice's rows whose stock it moves itself: all but those billing a submitted transfer.

	`as_user` counts only a transfer the user may read.
	"""
	billed = invoice.doctype in TRANSFER_DOCTYPES and cstr(
		_billed_transfer_name(invoice.doctype, invoice.items)
	)
	if not billed or not _is_submitted(TRANSFER_DOCTYPES[invoice.doctype], billed, as_user):
		return list(invoice.items)
	link_field = ROW_LINK_FIELDS[invoice.doctype][0]
	return [row for row in invoice.items if row.get(link_field) != billed]


def _is_submitted(doctype, name, as_user):
	"""Whether the transfer is submitted; with `as_user`, only one the user may read is."""
	if frappe.db.get_value(doctype, name, "docstatus") != 1:
		return False
	return not as_user or frappe.has_permission(doctype, "read", name)


def billed_transfer(invoice, for_update=False):
	"""Return the transfer an invoice (not a return) bills, which its rows link to."""
	if invoice.get("return_against"):
		return None
	name = _billed_transfer_name(invoice.doctype, invoice.items)
	return frappe.get_doc(TRANSFER_DOCTYPES[invoice.doctype], name, for_update=for_update) if name else None


def transferred_rows(invoice):
	"""Return the item rows of the submitted transfers made from the invoice, with the serial numbers they moved."""
	doctype = TRANSFER_DOCTYPES[invoice.doctype]
	return frappe.get_all(
		_items_doctype(doctype),
		filters={"parenttype": doctype, SOURCE_LINK_FIELDS[doctype][0]: invoice.name, "docstatus": 1},
		fields=["item_code", "serial_no"],
	)


def source_invoice_name(transfer) -> str | None:
	"""Return the invoice a delivery note or receipt moves the stock of, which its rows link to."""
	link_field = SOURCE_LINK_FIELDS[transfer.doctype][0]
	return next((row.get(link_field) for row in transfer.items if row.get(link_field)), None)


def _source_invoice(transfer):
	name = source_invoice_name(transfer)
	return frappe.get_doc(TRANSFER_INVOICES[transfer.doctype], name) if name else None


def _locked_source_invoice(transfer):
	"""Lock and return the transfer's invoice, which must be submitted."""
	name = source_invoice_name(transfer)
	if not name:
		return None
	invoice = frappe.get_doc(TRANSFER_INVOICES[transfer.doctype], name, for_update=True)
	if invoice.docstatus != 1:
		frappe.throw(_("{0} must be submitted before its stock is transferred.").format(invoice.name))
	return invoice


def _source_transfers(invoice, docstatus, for_update=False, **filters):
	"""Return the delivery notes or receipts made from the invoice at the docstatus, oldest first; their rows
	link to it."""
	doctype = TRANSFER_DOCTYPES[invoice.doctype]
	link_field = SOURCE_LINK_FIELDS[doctype][0]
	# PostgreSQL refuses a distinct locking read.
	names = frappe.db.get_values(
		_items_doctype(doctype),
		{"parenttype": doctype, link_field: invoice.name, "docstatus": docstatus},
		"parent",
		pluck=True,
		order_by=None,
		for_update=for_update,
	)
	if not names:
		return []
	return frappe.db.get_values(
		doctype,
		{"name": ["in", sorted(set(names))], "docstatus": docstatus, **filters},
		"name",
		pluck=True,
		order_by="creation asc",
		for_update=for_update,
	)


def _billed_transfer_name(invoice_doctype, rows):
	link_field = ROW_LINK_FIELDS[invoice_doctype][0]
	return next((row.get(link_field) for row in rows if row.get(link_field)), None)


def _items_doctype(doctype):
	return frappe.get_meta(doctype).get_field("items").options


def _create_auto_transfer(invoice) -> bool:
	"""Submit transfers of the tracked invoice rows still to transfer; a return makes one per transfer it
	takes stock back to. Return whether it made any."""
	if not invoice.get("make_auto_stock_transfer"):
		return False
	rows = _stock_rows(invoice)
	if not rows:
		return False
	for return_against, transfer_rows in _transfer_groups(invoice, rows):
		transfer = frappe.get_doc(
			{
				"doctype": TRANSFER_DOCTYPES[invoice.doctype],
				invoice.party_field: invoice.party,
				"posting_date": invoice.posting_date,
				"posting_time": invoice.posting_time,
				"return_against": return_against,
				"items": _located_rows(invoice, transfer_rows),
			}
		).insert(ignore_permissions=True)
		transfer.submit()
	return True


def _store_pending_quantities(invoice):
	"""Store what each row has transferred, in its unit, and what the invoice has left to transfer."""
	pending = pending_quantities(invoice, for_update=True)
	sign = -1 if invoice.get("return_against") else 1
	moved_field = "received_qty" if invoice.is_purchase else "delivered_qty"
	for row in invoice.items:
		moved = abs(as_decimal(row.stock_qty)) - pending[row.name] if row.name in pending else 0
		row.db_set(moved_field, sign * moved / as_decimal(row.conversion_factor or 1), update_modified=False)
	if invoice.is_purchase:
		invoice.db_set("per_received", _per_received(invoice, pending), update_modified=False)
	else:
		invoice.db_set("stock_not_transferred", sum(pending.values()), update_modified=False)


def _per_received(invoice, pending):
	"""The share of the tracked rows' stock quantity received; all of it when no row tracks stock."""
	tracked = sum(abs(as_decimal(row.stock_qty)) for row in invoice.items if row.name in pending)
	if not tracked:
		return 100
	return flt((tracked - sum(pending.values())) / tracked * 100, 2)


def _moved_quantities(invoice, exclude, for_update):
	"""Sum by invoice row what the submitted transfers made from it moved, read like `returned_rows`; a row that
	bills a submitted transfer moved all its stock."""
	doctype = TRANSFER_DOCTYPES[invoice.doctype]
	link_field, detail_field = SOURCE_LINK_FIELDS[doctype]
	filters = {"parenttype": doctype, link_field: invoice.name, "docstatus": 1}
	if exclude:
		filters["parent"] = ["!=", exclude]
	moved = defaultdict(as_decimal)
	rows = frappe.db.get_values(
		_items_doctype(doctype),
		filters,
		[detail_field, "stock_qty"],
		as_dict=True,
		order_by=None,
		for_update=for_update,
	)
	for row in rows:
		moved[row[detail_field]] += abs(as_decimal(row.stock_qty))
	billed = _billed_transfer_name(invoice.doctype, invoice.items)
	if billed and billed != exclude and frappe.db.get_value(doctype, billed, "docstatus") == 1:
		billed_field = ROW_LINK_FIELDS[invoice.doctype][0]
		for row in invoice.items:
			if row.get(billed_field) == billed:
				moved[row.name] += abs(as_decimal(row.stock_qty))
	return moved


def update_original_billed_status(transfer):
	"""A return changes what its original has left to bill, unless the original was made from an invoice."""
	if not transfer.return_against:
		return
	original = frappe.get_doc(transfer.doctype, transfer.return_against)
	if not source_invoice_name(original):
		_store_billed_status(original)


def _update_billed_status(invoice):
	transfer = billed_transfer(invoice, for_update=True)
	if transfer:
		_store_billed_status(transfer)


def _store_billed_status(transfer):
	"""Store the share of the stock the transfer kept, net of its returns, that its invoices bill, and its status."""
	kept = kept_quantities(transfer, for_update=True)
	left = _unbilled_quantities(transfer, kept, _billed_rows(transfer, for_update=True))
	moved = sum(kept.values())
	unbilled = sum(max(quantity, 0) for quantity in left.values())
	transfer.per_billed = flt((moved - unbilled) / moved * 100, 2) if moved > 0 else 0
	transfer.db_set("per_billed", transfer.per_billed, update_modified=False)
	store_status(transfer)


def _validate_billable(transfer):
	"""Allow billing only a submitted transfer that is not a return and was not made from an invoice."""
	if transfer.docstatus != 1:
		frappe.throw(_("{0} must be submitted before it is billed.").format(transfer.name))
	if invoice := source_invoice_name(transfer):
		frappe.throw(_("{0} was made from invoice {1}.").format(transfer.name, invoice))
	if transfer.return_against:
		frappe.throw(_("A return cannot be billed."))


def _bill_transfer(transfer, invoice):
	"""Keep on an invoice mapped from the transfer only what its invoices have not billed yet, at the
	transfer's rates and discounts per the row's unit."""
	_validate_billable(transfer)
	billed_rows = _billed_rows(transfer)
	# Each row bills what it has left, within what its item and batch have left, which submits check.
	left = _unbilled_row_quantities(transfer, billed_rows)
	item_left = _unbilled_quantities(transfer, kept_quantities(transfer), billed_rows)
	billed_serials = serial_numbers_in(billed_rows)
	sources = {row.name: row for row in transfer.items}
	detail_field = ROW_LINK_FIELDS[invoice.doctype][1]
	# The party's currency and exchange rate, which the transfer's rates convert to.
	invoice.populate_party_defaults()
	rows = []
	for row in invoice.items:
		source, key = row.get(detail_field), (row.item_code, row.batch_no or "")
		quantity = max(min(abs(as_decimal(row.stock_qty)), left[source], item_left[key]), 0)
		if quantity:
			left[source] -= quantity
			item_left[key] -= quantity
			_bill_row(invoice, row, sources[source], quantity)
			row.serial_no = _unbilled_serials(row.serial_no, billed_serials, quantity)
			rows.append(row)
	if not rows:
		frappe.throw(_("{0} is already fully billed.").format(transfer.name))
	invoice.set("items", rows)
	invoice.fill_mapped_values()


def _bill_row(invoice, row, source, stock_qty):
	row.stock_qty = stock_qty
	row.qty = None  # populate_units derives it from the stock quantity
	# A transfer row's rate is net of its discount per unit, as an invoice row's is, in the company currency.
	price = as_decimal(source.rate) + as_decimal(source.discount_amount)
	row.price_list_rate = in_invoice_currency(invoice, price)
	# An invoice keeps its transfer's rate, which a standard rate must not replace. A sale fills a delivery note
	# without a rate with the standard rate; a bill keeps a receipt's zero rate, which valued its stock.
	row.is_manual_rate = int(invoice.is_purchase or bool(price))
	row.discount_percentage = source.discount_percentage
	if not as_decimal(source.discount_percentage):
		row.discount_amount = in_invoice_currency(invoice, source.discount_amount)


def _unbilled_serials(value, billed_serials, stock_qty):
	"""Return the row's first serial numbers no invoice has billed, one per unit billed, as ERPNext did."""
	serials = [serial for serial in parse_serial_numbers(value) if serial not in billed_serials]
	return format_serial_numbers(serials[: int(stock_qty)])


def _unbilled_quantities(transfer, kept, billed_rows):
	"""Return what the transfer kept and the billed rows have not billed yet, per item and batch."""
	return remaining_quantities(kept, _billing_rows(transfer, billed_rows))


def _unbilled_row_quantities(transfer, billed_rows):
	"""Map each transfer row to what it kept and the billed rows have not billed yet."""
	kept = unreturned_quantities(transfer, returned_rows(transfer))
	detail_field = ROW_LINK_FIELDS[TRANSFER_INVOICES[transfer.doctype]][1]
	return untaken_quantities(transfer.items, kept, _billing_rows(transfer, billed_rows), detail_field)


def _billing_rows(transfer, rows):
	"""Return the rows that bill the transfer's items; free items and other lines bill none of it."""
	items = {row.item_code for row in transfer.items}
	return [row for row in rows if row.get("item_code") in items and not row.get("is_free_item")]


def _billed_rows(transfer, for_update=False):
	"""Return the item rows of the submitted invoices, not returns, that bill the transfer, read like
	`returned_rows`."""
	doctype = TRANSFER_INVOICES[transfer.doctype]
	items_doctype = _items_doctype(doctype)
	link_field = ROW_LINK_FIELDS[doctype][0]
	# Purchase invoice rows have no is_free_item field.
	rows = frappe.db.get_values(
		items_doctype,
		{"parenttype": doctype, link_field: transfer.name, "docstatus": 1},
		"*",
		as_dict=True,
		order_by=None,
		for_update=for_update,
	)
	if not rows:
		return []
	invoices = set(
		frappe.db.get_values(
			doctype,
			{"name": ["in", sorted({row.parent for row in rows})], "return_against": ("is", "not set")},
			"name",
			pluck=True,
			order_by=None,
			for_update=for_update,
		)
	)
	return [row for row in rows if row.parent in invoices]


def _transfer_pending_stock(invoice, transfer):
	rows = _stock_rows(invoice)
	if not rows:
		frappe.throw(_("Invoice {0} has no stock left to transfer.").format(invoice.name))
	warehouse = default_location(invoice)
	# A return reverses one transfer; the stock it takes back to the others is mapped once this one is in.
	transfer.return_against, rows = _transfer_groups(invoice, rows)[0]
	transfer.set("items", [{"warehouse": warehouse, **row} for row in rows])
	transfer.calculate()


def _transfer_groups(invoice, rows) -> list[tuple[str | None, list[dict]]]:
	"""Group the rows to transfer by the original transfer they take stock back to; a sale or purchase
	returns none."""
	if not invoice.get("return_against"):
		return [(None, rows)]
	original = frappe.get_doc(invoice.doctype, invoice.return_against)
	originals = [_returnable(original, name) for name in _returned_transfers(original)]
	# Each return row's original invoice row, whose transfer rows it takes stock back from first.
	link_field = RETURN_LINK_FIELDS[invoice.doctype]
	invoice_rows = {row.name: row.get(link_field) for row in invoice.items}
	detail_field = SOURCE_LINK_FIELDS[TRANSFER_DOCTYPES[invoice.doctype]][1]
	groups = defaultdict(list)
	for row in rows:
		for name, part in _split_return_row(row, originals, invoice_rows.get(row[detail_field])):
			groups[name].append(part)
	return [(transfer.name, groups[transfer.name]) for transfer in originals if groups[transfer.name]]


def _returned_transfers(original) -> list[str]:
	"""Return the original invoice's transfers, as a return transfer must reverse one: the one the original
	bills, then those made from it, on submit or by hand, oldest first."""
	billed = _billed_transfer_name(original.doctype, original.items)
	names = [billed] if billed else []
	names += _source_transfers(original, 1, return_against=("is", "not set"))
	if not names:
		frappe.throw(_("Invoice {0} has no stock transfer to return stock against.").format(original.name))
	return names


def _returnable(original, name):
	"""What a transfer of the original invoice has left to take back, row by row, with the invoice row
	each row moved: the row it was made from, or the row that bills it."""
	transfer = frappe.get_doc(TRANSFER_DOCTYPES[original.doctype], name)
	returned = returned_rows(transfer)
	taken = serial_numbers_in(returned)
	left = unreturned_quantities(transfer, returned)
	billing_rows = {row.get(ROW_LINK_FIELDS[original.doctype][1]): row.name for row in original.items}
	source_field = SOURCE_LINK_FIELDS[transfer.doctype][1]
	rows = [
		frappe._dict(
			name=row.name,
			key=(row.item_code, row.batch_no or ""),
			invoice_row=row.get(source_field) or billing_rows.get(row.name),
			left=left[row.name],
			warehouse=row.warehouse,
			stock_rate=as_decimal(row.rate) / as_decimal(row.conversion_factor or 1),
			serials=[serial for serial in parse_serial_numbers(row.serial_no) if serial not in taken],
		)
		for row in transfer.items
	]
	return frappe._dict(name=name, link_field=RETURN_LINK_FIELDS[transfer.doctype], rows=rows)


def _split_return_row(row, originals, invoice_row):
	"""Split a return row over the original transfers' rows, in order, by what each has left to take back;
	the rows that moved the returned invoice row, in any transfer, come first. What none has left stays on
	the first transfer, unlinked, whose return checks then refuse it."""
	key = (row["item_code"], row["batch_no"] or "")
	quantity = abs(as_decimal(row["stock_qty"]))
	listed = parse_serial_numbers(row["serial_no"])
	parts = []
	sources = [(original, source) for original in originals for source in original.rows]
	for original, source in sorted(sources, key=lambda pair: pair[1].invoice_row != invoice_row):
		if source.key != key:
			continue
		if listed:
			serials = [serial for serial in listed if serial in source.serials]
			count = as_decimal(len(serials))
		else:
			# An invoice row may leave its serial numbers to the transfer, which picks them.
			count = min(quantity, max(source.left, 0))
			serials = source.serials[: int(count)]
		if not count:
			continue
		# A linked part posts at its row's rate, so it shows that rate, per its own unit.
		rate = source.stock_rate * as_decimal(row["conversion_factor"])
		link = {original.link_field: source.name, "warehouse": source.warehouse, "rate": rate}
		parts.append((original.name, _return_part(row, count, serials, link)))
		source.left -= count
		source.serials = [serial for serial in source.serials if serial not in serials]
		listed = [serial for serial in listed if serial not in serials]
		quantity -= count
		if quantity <= 0:
			return parts
	return [*parts, (originals[0].name, _return_part(row, quantity, listed, {}))]


def _return_part(row, stock_qty, serials, link):
	return {
		**row,
		**link,
		"qty": None,
		"stock_qty": -stock_qty,
		"serial_no": format_serial_numbers(serials),
	}


def _located_rows(invoice, rows):
	"""Move each row through the warehouse of the original row it returns, else the default location."""
	if all(row.get("warehouse") for row in rows):
		return rows
	warehouse = _stock_location(invoice)
	return [{"warehouse": warehouse, **row} for row in rows]


def _stock_location(invoice) -> str:
	location = default_location(invoice)
	if location:
		return location
	if _is_pos_sale(invoice):
		frappe.throw(_("POS Warehouse is not set. Please set it on POS Settings"))
	label = frappe.get_meta("Books Defaults").get_label(_location_field(invoice))
	frappe.throw(_("Set {0} in Books Defaults to transfer stock automatically.").format(label))


def _is_pos_sale(invoice) -> bool:
	return invoice.transaction_type == "sales" and bool(invoice.get("is_pos"))


def _location_field(invoice) -> str:
	# A quote ships like the sales invoice made from it.
	return "purchase_receipt_location" if invoice.transaction_type == "purchase" else "delivery_note_location"


def _pos_location() -> str | None:
	profile = pos_profile()
	profile_location = profile and frappe.db.get_value("Books POS Profile", profile, "warehouse")
	return profile_location or frappe.db.get_single_value("Books POS Settings", "warehouse")


def _stock_rows(invoice) -> list[dict]:
	"""Return the rows still to transfer, negative for a return like the invoice's own, linked to their
	invoice rows. A transfer row's rate and discount are per its unit, in the company currency; its rate is
	the invoice row's net amount per unit, so the transfer is worth what the invoice posts, as in ERPNext."""
	pending = pending_quantities(invoice)
	# An invoice posted before rows posted net posted them before their discounts: the transfer takes that.
	gross = invoice.posts_rows_gross()
	amounts = _company_amounts(invoice, pending, gross)
	sign = -1 if invoice.get("return_against") else 1
	exchange_rate = as_decimal(invoice.conversion_rate or 1)
	link_field, detail_field = SOURCE_LINK_FIELDS[TRANSFER_DOCTYPES[invoice.doctype]]
	rows = []
	for row in invoice.items:
		if not pending.get(row.name):
			continue
		rows.append(
			{
				"item_code": row.item_code,
				"item_name": row.item_name,
				"description": row.description,
				"uom": row.uom or row.stock_uom,
				"qty": None,
				"stock_uom": row.stock_uom,
				"stock_qty": sign * pending[row.name],
				"conversion_factor": row.conversion_factor or 1,
				"batch_no": row.batch_no,
				"serial_no": row.serial_no,
				"rate": amounts[row.name] * as_decimal(row.conversion_factor or 1) / pending[row.name],
				"discount_amount": 0 if gross else as_decimal(row.discount_amount) * exchange_rate,
				"discount_percentage": 0 if gross else row.discount_percentage,
				"gst_hsn_code": row.gst_hsn_code,
				link_field: invoice.name,
				detail_field: row.name,
			}
		)
	return rows


def _company_amounts(invoice, pending, gross):
	"""Each pending row's share of its posted amount in the company currency. The invoice posts its rows in
	one rounded total, so each share rounds with the running total and the shares add up to that total."""
	exchange_rate = as_decimal(invoice.conversion_rate or 1)
	amounts, total, posted = {}, as_decimal(0), as_decimal(0)
	for row in invoice.items:
		if not pending.get(row.name):
			continue
		share = pending[row.name] / abs(as_decimal(row.stock_qty))
		total += abs(invoice.posted_amount(row, gross)) * exchange_rate * share
		amounts[row.name] = rounded(total) - posted
		posted += amounts[row.name]
	return amounts
