from collections import defaultdict

import frappe
from frappe import _
from frappe.model.mapper import get_mapped_doc

from frappe_books.accounting.money import as_decimal, rounded
from frappe_books.accounting.returns import RETURN_ROW_FIELD
from frappe_books.commerce.pos import pos_profile
from frappe_books.commerce.pricing import in_invoice_currency
from frappe_books.inventory.returns import (
	batch_quantities,
	remaining_quantities,
	returned_rows,
	unreturned_quantities,
	validate_moved_quantities,
)
from frappe_books.inventory.stock import (
	format_quantity,
	gross_amount,
	item_discount,
	net_rate,
	parse_serial_numbers,
)

# Fields an invoice and its transfer do not share when one is mapped from the other.
UNSHARED_FIELDS = ["date", "number_series", "terms", "attachment", "is_returned", "return_against"]


def default_location(invoice) -> str | None:
	"""Return the POS inventory of a POS sale, else the Books Defaults transfer location."""
	if _is_pos_sale(invoice) and (location := _pos_location()):
		return location
	return frappe.db.get_single_value("Books Defaults", _location_field(invoice))


def validate_invoice(invoice):
	"""Stop an invoice and the others made from its transfer from billing more than the transfer kept."""
	transfer = billed_transfer(invoice, for_update=True)
	if not transfer:
		return
	_validate_billable(transfer)
	_validate_party(invoice, transfer)
	validate_moved_quantities(
		transfer,
		_billing_rows(transfer, [*_billed_rows(transfer, for_update=True), *invoice.items]),
		_("Invoices of {0} exceed the quantity of {1} in {2}."),
		moved=_kept_quantities(transfer, for_update=True),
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
	doctype = linked_doctype(invoice.doctype)
	names = _made_transfers(invoice, for_update=True)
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
	doctype = linked_doctype(invoice.doctype)
	transfers = frappe.get_all(
		doctype, filters={"back_reference": invoice.name, "docstatus": 2}, pluck="name"
	)
	if invoice.back_reference in transfers:
		# The link back to the transfer would block deleting it.
		invoice.db_set("back_reference", None, update_modified=False)
	for name in transfers:
		frappe.delete_doc(doctype, name)


def validate_transfer(transfer):
	"""Lock the transfer's invoice, which must be submitted, and stop the transfer from moving more of an item
	than the invoice has left to transfer."""
	if not transfer.back_reference:
		return
	invoice = _invoice(transfer, for_update=True)
	if invoice.docstatus != 1:
		frappe.throw(_("{0} must be submitted before its stock is transferred.").format(invoice.name))
	_validate_party(transfer, invoice)
	items = {row.name: row.item for row in invoice.items}
	left = defaultdict(as_decimal)
	for row_name, quantity in pending_quantities(invoice, exclude=transfer.name, for_update=True).items():
		left[items[row_name]] += quantity
	requested = defaultdict(as_decimal)
	for row in transfer.items:
		requested[row.item] += abs(as_decimal(row.quantity))
	for item, quantity in requested.items():
		if item in left and quantity > left[item]:
			frappe.throw(
				_("Invoice {0} has only {1} of {2} left to transfer.").format(
					invoice.name, format_quantity(left[item]), item
				)
			)


def update_invoice_balance(transfer):
	"""Store what the transfer's invoice still has to transfer after a submit or cancel."""
	if transfer.back_reference:
		_store_pending_quantities(_invoice(transfer))


def map_invoice_transfer(invoice_doctype, invoice_name):
	"""Return an unsaved Shipment or Purchase Receipt of what a submitted invoice has not transferred."""
	return get_mapped_doc(
		invoice_doctype,
		invoice_name,
		{
			invoice_doctype: {
				"doctype": linked_doctype(invoice_doctype),
				"validation": {"docstatus": ["=", 1]},
				"field_map": {"name": "back_reference"},
				"field_no_map": UNSHARED_FIELDS,
			},
		},
		postprocess=_transfer_pending_stock,
	)


def map_transfer_invoice(transfer_doctype, transfer_name):
	"""Return an unsaved invoice that bills a submitted shipment or purchase receipt."""
	invoice_doctype = linked_doctype(transfer_doctype)
	return get_mapped_doc(
		transfer_doctype,
		transfer_name,
		{
			transfer_doctype: {
				"doctype": invoice_doctype,
				"validation": {"docstatus": ["=", 1]},
				"field_map": {"name": "back_reference"},
				"field_no_map": UNSHARED_FIELDS,
			},
			_items_doctype(transfer_doctype): {"doctype": _items_doctype(invoice_doctype)},
		},
		postprocess=_bill_transfer,
	)


def pending_quantities(invoice, exclude=None, *, for_update=False):
	"""Return each tracked invoice row's quantity that no submitted transfer has moved yet."""
	transferred = _transferred_quantities(invoice, exclude, for_update)
	tracked = set(
		frappe.get_all(
			"Books Item",
			filters={"name": ["in", sorted({row.item for row in invoice.items})], "track_item": 1},
			pluck="name",
		)
	)
	pending = {}
	for row in invoice.items:
		if row.item not in tracked:
			continue
		quantity = abs(as_decimal(row.quantity))
		moved = min(quantity, transferred[row.item])
		transferred[row.item] -= moved
		pending[row.name] = quantity - moved
	return pending


def billed_transfer(invoice, for_update=False):
	"""Return the transfer an invoice (not a return) links to without having made it: the one it bills."""
	if invoice.get("return_against"):
		return None
	transfer = _linked_transfer(invoice, for_update)
	return transfer if transfer and transfer.back_reference != invoice.name else None


def transferred_rows(invoice):
	"""Return the item rows of the submitted transfers made from the invoice, with the serial numbers they moved."""
	doctype = linked_doctype(invoice.doctype)
	names = frappe.get_all(doctype, filters={"back_reference": invoice.name, "docstatus": 1}, pluck="name")
	if not names:
		return []
	return frappe.get_all(
		_items_doctype(doctype),
		filters={"parenttype": doctype, "parent": ["in", names]},
		fields=["item", "serial_number"],
	)


def linked_doctype(doctype) -> str:
	"""Return the transfer doctype of an invoice doctype, or the invoice doctype of a transfer doctype."""
	return frappe.get_meta(doctype).get_field("back_reference").options


def _linked_transfer(invoice, for_update=False):
	if not invoice.get("back_reference"):
		return None
	return frappe.get_doc(linked_doctype(invoice.doctype), invoice.back_reference, for_update=for_update)


def _invoice(transfer, for_update=False):
	return frappe.get_doc(linked_doctype(transfer.doctype), transfer.back_reference, for_update=for_update)


def _made_transfers(invoice, for_update=False):
	"""Return the submitted transfers made from the invoice, which link back to it, read like `returned_rows`."""
	return frappe.db.get_values(
		linked_doctype(invoice.doctype),
		{"back_reference": invoice.name, "docstatus": 1},
		"name",
		pluck=True,
		order_by="creation asc",
		for_update=for_update,
	)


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
				"doctype": linked_doctype(invoice.doctype),
				"party": invoice.party,
				"date": invoice.date,
				"back_reference": invoice.name,
				"return_against": return_against,
				"items": _located_rows(invoice, transfer_rows),
			}
		).insert(ignore_permissions=True)
		transfer.submit()
		if not invoice.back_reference:
			frappe.db.set_value(
				invoice.doctype, invoice.name, "back_reference", transfer.name, update_modified=False
			)
			invoice.back_reference = transfer.name
	return True


def _store_pending_quantities(invoice):
	"""Store what the invoice and each of its rows still have to transfer."""
	pending = pending_quantities(invoice, for_update=True)
	for row in invoice.items:
		row.db_set("stock_not_transferred", pending.get(row.name, 0), update_modified=False)
	invoice.db_set("stock_not_transferred", sum(pending.values()), update_modified=False)


def _transferred_quantities(invoice, exclude, for_update):
	"""Sum the submitted transfers made from the invoice and the one it links to, billed or made automatically,
	read like `returned_rows`."""
	doctype = linked_doctype(invoice.doctype)
	names = set(_made_transfers(invoice, for_update))
	if invoice.back_reference and frappe.db.get_value(doctype, invoice.back_reference, "docstatus") == 1:
		names.add(invoice.back_reference)
	names.discard(exclude)
	quantities = defaultdict(as_decimal)
	if not names:
		return quantities
	rows = frappe.db.get_values(
		_items_doctype(doctype),
		{"parent": ["in", sorted(names)], "parenttype": doctype},
		["item", "quantity"],
		as_dict=True,
		order_by=None,
		for_update=for_update,
	)
	for row in rows:
		quantities[row.item] += abs(as_decimal(row.quantity))
	return quantities


def update_original_billed_status(transfer):
	"""A return changes what its original has left to bill, unless the original was made from an invoice."""
	if not transfer.return_against:
		return
	original = frappe.get_doc(transfer.doctype, transfer.return_against)
	if not original.back_reference:
		_store_billed_status(original)


def _update_billed_status(invoice):
	transfer = billed_transfer(invoice, for_update=True)
	if transfer:
		_store_billed_status(transfer)


def _store_billed_status(transfer):
	"""Flag the transfer as fully billed while its invoices bill all it kept, net of its returns."""
	left = _unbilled_quantities(transfer, _kept_quantities(transfer, for_update=True), for_update=True)
	is_fully_billed = not any(quantity > 0 for quantity in left.values())
	transfer.db_set("is_fully_billed", int(is_fully_billed), update_modified=False)


def _validate_party(document, source):
	"""A document made from another is for its party, as ERPNext compares them."""
	if document.party != source.party:
		frappe.throw(_("A document made from {0} must use its party.").format(source.name))


def _validate_billable(transfer):
	"""Allow billing only a submitted transfer that is not a return and was not made from an invoice."""
	if transfer.docstatus != 1:
		frappe.throw(_("{0} must be submitted before it is billed.").format(transfer.name))
	if transfer.back_reference:
		frappe.throw(_("{0} was made from invoice {1}.").format(transfer.name, transfer.back_reference))
	if transfer.return_against:
		frappe.throw(_("A return cannot be billed."))


def _bill_transfer(transfer, invoice):
	"""Keep on an invoice mapped from the transfer only what its invoices have not billed yet."""
	_validate_billable(transfer)
	left = _unbilled_quantities(transfer, _kept_quantities(transfer))
	# The party's currency and exchange rate, which the transfer's rates convert to.
	invoice.populate_party_defaults()
	rows = []
	for row in invoice.items:
		key = (row.item, row.batch or "")
		quantity = min(abs(as_decimal(row.quantity)), left[key])
		left[key] -= quantity
		if quantity > 0:
			_bill_row(invoice, row, quantity)
			rows.append(row)
	if not rows:
		frappe.throw(_("{0} is already fully billed.").format(transfer.name))
	invoice.set("items", rows)
	invoice.fill_mapped_values()


def _bill_row(invoice, row, quantity):
	"""Bill the row's quantity at its rate and discount, which a transfer keeps in the company currency. A
	fixed discount, which the transfer applies without a percentage, is billed in its share."""
	share = quantity / abs(as_decimal(row.quantity))
	row.quantity = quantity
	row.transfer_quantity = None  # populate_units derives it from the quantity
	row.rate = in_invoice_currency(invoice, row.rate)
	# An invoice keeps its transfer's rate, which a standard rate must not replace. A sale fills a shipment
	# without a rate with the standard rate; a bill keeps a receipt's zero rate, which valued its stock.
	row.is_manual_rate = int(invoice.is_purchase or bool(row.rate))
	row.set_item_discount_amount = 0 if as_decimal(row.item_discount_percent) else 1
	row.item_discount_amount = rounded(
		in_invoice_currency(invoice, as_decimal(row.item_discount_amount) * share), invoice.currency
	)


def _kept_quantities(transfer, for_update=False):
	"""Return what the transfer moved less what its returns took back, per item and batch, as ERPNext bills."""
	return remaining_quantities(
		batch_quantities(transfer.items), returned_rows(transfer, for_update=for_update)
	)


def _unbilled_quantities(transfer, kept, for_update=False):
	"""Return what the transfer kept and its invoices have not billed yet, per item and batch."""
	return remaining_quantities(kept, _billing_rows(transfer, _billed_rows(transfer, for_update)))


def _billing_rows(transfer, rows):
	"""Return the rows that bill the transfer's items; free items and other lines bill none of it."""
	items = {row.item for row in transfer.items}
	return [row for row in rows if row.item in items and not row.get("is_free_item")]


def _billed_rows(transfer, for_update=False):
	"""Return the item rows of the submitted invoices made from the transfer, read like `returned_rows`."""
	doctype = linked_doctype(transfer.doctype)
	names = frappe.db.get_values(
		doctype,
		{"back_reference": transfer.name, "return_against": ("is", "not set"), "docstatus": 1},
		"name",
		pluck=True,
		order_by=None,
		for_update=for_update,
	)
	if not names:
		return []
	return frappe.db.get_values(
		_items_doctype(doctype),
		{"parenttype": doctype, "parent": ["in", names]},
		# Purchase invoice rows have no is_free_item field.
		"*",
		as_dict=True,
		order_by=None,
		for_update=for_update,
	)


def _transfer_pending_stock(invoice, transfer):
	rows = _stock_rows(invoice)
	if not rows:
		frappe.throw(_("Invoice {0} has no stock left to transfer.").format(invoice.name))
	location = default_location(invoice)
	# A return reverses one transfer; the stock it takes back to the others is mapped once this one is in.
	transfer.return_against, rows = _transfer_groups(invoice, rows)[0]
	transfer.set("items", [{"location": location, **row} for row in rows])
	transfer.calculate()


def _transfer_groups(invoice, rows) -> list[tuple[str | None, list[dict]]]:
	"""Group the rows to transfer by the original transfer they take stock back to; a sale or purchase
	returns none."""
	if not invoice.get("return_against"):
		return [(None, rows)]
	doctype = linked_doctype(invoice.doctype)
	originals = [_returnable(doctype, name) for name in _returned_transfers(invoice)]
	groups = defaultdict(list)
	for row in rows:
		for name, part in _split_return_row(row, originals):
			groups[name].append(part)
	return [(original.name, groups[original.name]) for original in originals if groups[original.name]]


def _returned_transfers(invoice) -> list[str]:
	"""Return the original invoice's transfers, as a return transfer must reverse one: the one the original
	links to, which it bills or made, then those made from it, oldest first."""
	doctype = linked_doctype(invoice.doctype)
	linked = frappe.db.get_value(invoice.doctype, invoice.return_against, "back_reference")
	names = [linked] if linked else []
	names += frappe.get_all(
		doctype,
		filters={
			"back_reference": invoice.return_against,
			"return_against": ("is", "not set"),
			"docstatus": 1,
		},
		order_by="creation asc",
		pluck="name",
	)
	if not names:
		frappe.throw(
			_("Invoice {0} has no stock transfer to return stock against.").format(invoice.return_against)
		)
	return list(dict.fromkeys(names))


def _returnable(doctype, name):
	"""What a transfer has left to take back, row by row: its quantity and serial numbers."""
	transfer = frappe.get_doc(doctype, name)
	returned = returned_rows(transfer)
	taken = {serial for row in returned for serial in parse_serial_numbers(row.serial_number)}
	left = unreturned_quantities(transfer, returned)
	rows = [
		frappe._dict(
			name=row.name,
			key=(row.item, row.batch or ""),
			left=left[row.name],
			# What a return part takes from the row: its unit, the rate it is valued at, and the location its
			# stock left.
			row_values={
				"transfer_unit": row.transfer_unit,
				"unit_conversion_factor": row.unit_conversion_factor,
				"rate": net_rate(row),
				"location": row.location,
			},
			serials=[serial for serial in parse_serial_numbers(row.serial_number) if serial not in taken],
		)
		for row in transfer.items
	]
	return frappe._dict(name=name, rows=rows)


def _split_return_row(row, originals):
	"""Split a return row over the original transfers' rows, in order, by what each has left to take back,
	linking each part to its row. What none has left stays on the first transfer, unlinked, whose return
	checks then refuse it."""
	key = (row["item"], row["batch"] or "")
	quantity = abs(as_decimal(row["quantity"]))
	listed = parse_serial_numbers(row["serial_number"])
	parts = []
	for original in originals:
		for source in original.rows:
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
			parts.append(
				(original.name, _return_part({**row, **source.row_values}, count, serials, source.name))
			)
			source.left -= count
			source.serials = [serial for serial in source.serials if serial not in serials]
			listed = [serial for serial in listed if serial not in serials]
			quantity -= count
			if quantity <= 0:
				return parts
	return [*parts, (originals[0].name, _return_part(row, quantity, listed, None))]


def _return_part(row, quantity, serials, source_row):
	"""A part of a return row; one linked to a transfer row has that row's unit and location, as its return
	checks."""
	return {
		**row,
		RETURN_ROW_FIELD: source_row,
		"quantity": -quantity,
		"transfer_quantity": None,
		"serial_number": "\n".join(serials) or None,
	}


def _located_rows(invoice, rows):
	"""Move each row through the location of the original row it returns, else the default location."""
	if all(row.get("location") for row in rows):
		return rows
	location = _stock_location(invoice)
	return [{"location": location, **row} for row in rows]


def _stock_location(invoice) -> str:
	location = default_location(invoice)
	if location:
		return location
	if _is_pos_sale(invoice):
		frappe.throw(_("POS Inventory is not set. Please set it on POS Settings"))
	label = frappe.get_meta("Books Defaults").get_label(_location_field(invoice))
	frappe.throw(_("Set {0} in Books Defaults to transfer stock automatically.").format(label))


def _is_pos_sale(invoice) -> bool:
	return invoice.transaction_type == "sales" and bool(invoice.get("is_pos"))


def _location_field(invoice) -> str:
	# A quote ships like the sales invoice made from it.
	return "purchase_receipt_location" if invoice.transaction_type == "purchase" else "shipment_location"


def _pos_location() -> str | None:
	profile = pos_profile()
	profile_location = profile and frappe.db.get_value("Books Pos Profile", profile, "inventory")
	return profile_location or frappe.db.get_single_value("Books Pos Settings", "inventory")


def _stock_rows(invoice) -> list[dict]:
	"""Return the rows still to transfer, negative for a return like the invoice's own. A row's rate is per
	stock unit, in the company currency: what the invoice posts for the row, net of its discount, per unit, so
	the transfer is worth what the invoice posts, as in ERPNext."""
	pending = pending_quantities(invoice)
	amounts = _company_amounts(invoice, pending)
	sign = -1 if invoice.get("return_against") else 1
	return [
		{
			"item": row.item,
			"transfer_unit": row.transfer_unit or row.unit,
			"transfer_quantity": None,
			"unit": row.unit,
			"batch": row.batch,
			"serial_number": row.serial_number,
			"quantity": sign * pending[row.name],
			"unit_conversion_factor": row.unit_conversion_factor or 1,
			"rate": amounts[row.name] / pending[row.name],
			"description": row.description,
			"hsn_code": row.hsn_code,
		}
		for row in invoice.items
		if pending.get(row.name)
	]


def _company_amounts(invoice, pending):
	"""Each pending row's share of its posted amount in the company currency. The invoice posts its rows in
	one rounded total, so each share rounds with the running total and the shares add up to that total."""
	exchange_rate = as_decimal(invoice.exchange_rate or 1)
	discount_apart = invoice.posts_discount_apart()
	amounts, total, posted = {}, as_decimal(0), as_decimal(0)
	for row in invoice.items:
		if not pending.get(row.name):
			continue
		share = pending[row.name] / abs(as_decimal(row.quantity))
		total += abs(invoice.posted_amount(row, discount_apart)) * exchange_rate * share
		amounts[row.name] = rounded(total) - posted
		posted += amounts[row.name]
	return amounts


def valued_gross(invoice) -> bool:
	"""Whether the transfer the invoice bills valued a discounted row before its discount, as transfers did
	before rows were worth their net amount."""
	if not invoice.get("back_reference"):
		return False
	rows = frappe.get_all(
		_items_doctype(linked_doctype(invoice.doctype)),
		filters={"parent": invoice.back_reference},
		fields=["rate", "quantity", "amount", "item_discount_percent", "item_discount_amount"],
	)
	return any(item_discount(row) and as_decimal(row.amount) == gross_amount(row) for row in rows)


def invoice_items(transfer) -> set:
	"""Return the items of the invoice a transfer was made from, whose rows keep the invoice's rates."""
	if not transfer.get("back_reference"):
		return set()
	doctype = linked_doctype(transfer.doctype)
	return set(
		frappe.get_all(
			_items_doctype(doctype),
			filters={"parenttype": doctype, "parent": transfer.back_reference},
			pluck="item",
		)
	)
