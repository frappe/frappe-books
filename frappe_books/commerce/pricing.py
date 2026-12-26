"""An invoice row's rate: standard rates, pricing rules and coupons."""

import json
from collections import defaultdict
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal

import frappe
from frappe import _

from frappe_books.accounting import returns
from frappe_books.accounting.money import as_decimal, company_currency, in_invoice_currency, sum_decimal
from frappe_books.commerce.pos import pos_profile
from frappe_books.settings import require_feature

# Besides the party and the date, the fields that standard rates follow.
RATE_FIELDS = ("selling_price_list", "buying_price_list", "currency", "conversion_rate")


def follow_edits(invoice, edits):
	"""Rows take the standard rates of a new party, date, price list or exchange rate.

	A typed rate is the row's own; a new item or unit takes the standard rate again, as in ERPNext.
	"""
	for row in invoice.items:
		edited = edits.of(row)
		if "price_list_rate" in edited:
			row.is_manual_rate = 1
		elif edited & {"item_code", "uom"}:
			row.is_manual_rate = 0
		if edited & {"discount_amount", "discount_percentage"} and is_rule_priced(row, "discount"):
			# The typed discount replaced the rule's, so undoing the rule must not clear it.
			row.pricing_rules = None
	# After the loop, so that a rate typed with the party or date is the row's own by now.
	if edits.fields & {invoice.party_field, invoice.date_field, *RATE_FIELDS}:
		clear_standard_rates(invoice)


def clear_standard_rates(invoice):
	"""Let rows take the standard rate again, except free rows, rates the user set and a return's rates."""
	if invoice.get("return_against"):
		return
	for row in invoice.items:
		if not (row.is_manual_rate or row.get("is_free_item")):
			row.price_list_rate = None


def reset_rules(invoice):
	"""Undo what pricing rules set on a sale or quote, free rows included, so they apply afresh."""
	applied = {rule.pricing_rule: rule.rate_or_discount for rule in invoice.pricing_rules}
	invoice.set("items", [row for row in invoice.items if not row.is_free_item])
	invoice.set("pricing_rules", [])
	for row in invoice.items:
		if row.pricing_rules:
			_reset_row(row, applied)


def apply_rules(invoice, drop_invalid_coupons=False):
	"""Apply a sale's or quote's best pricing rules and return the free rows they add.

	`drop_invalid_coupons` takes off coupons that cannot apply instead of refusing them.
	"""
	_apply_pricing(invoice, drop_invalid_coupons)
	return [row for row in invoice.items if row.is_free_item]


def fill_rates(invoice, rows):
	"""Give rows without a rate their standard rate, except free rows and rates the user set.

	A return's rows take the rates its original sold at.
	"""
	rows = [row for row in rows if not (row.price_list_rate or row.is_manual_rate or row.get("is_free_item"))]
	if not rows:
		return
	rates = returns.sold_rates(invoice) if invoice.get("return_against") else standard_rates(invoice)
	for row in rows:
		row.price_list_rate = standard_rate(row, rates)


def row_pricing_rule(row):
	"""The pricing rule a row got. ERPNext keeps a row's rules as a JSON list, or comma-separated."""
	value = row.get("pricing_rules")
	if not value:
		return None
	rules = json.loads(value) if value.startswith("[") else value.split(",")
	return rules[0] if rules else None


def is_rule_priced(row, field):
	"""Whether the row's pricing rule sets its "rate" or its "discount"."""
	price_type = _rate_or_discount(row_pricing_rule(row))
	if field == "rate":
		return price_type == "Rate"
	return price_type in ("Discount Percentage", "Discount Amount")


def _rate_or_discount(rule_name):
	"""Return what a price discount rule changes: its Rate, Discount Percentage or Discount Amount;
	None for other rules."""
	rule = rule_name and frappe.get_cached_value(
		"Books Pricing Rule", rule_name, ["price_or_product_discount", "rate_or_discount"], as_dict=True
	)
	return _price_type(rule) if rule else None


def _price_type(rule):
	return rule.rate_or_discount if rule.price_or_product_discount == "Price" else None


def price_list(invoice):
	"""The selling or buying price list of the document."""
	return invoice.get("buying_price_list" if invoice.is_purchase else "selling_price_list")


def standard_rates(invoice):
	"""Map (item, unit) to the rate, in the invoice currency, a row gets when nobody edits it;
	unit None is the item rate."""
	items = list({row.item_code for row in invoice.items})
	rates = {
		(item.name, None): in_invoice_currency(invoice, item.standard_rate)
		for item in frappe.get_all(
			"Books Item", filters={"name": ["in", items]}, fields=["name", "standard_rate"]
		)
	}
	if _uses_price_list(invoice):
		rates.update(_price_list_rates(invoice, items))
	return rates


def _uses_price_list(invoice):
	"""Whether the document has a price list and price lists are on; while off, its list is ignored."""
	return price_list(invoice) and frappe.db.get_single_value(
		"Books Accounting Settings", "enable_price_list"
	)


def _price_list_rates(invoice, items):
	"""The list's rates in the invoice currency; a list in the invoice currency gives them as entered."""
	name = price_list(invoice)
	is_literal = frappe.db.get_value("Books Price List", name, "currency") == invoice.currency
	return {
		(price.item_code, price.uom): as_decimal(price.price_list_rate)
		if is_literal
		else in_invoice_currency(invoice, price.price_list_rate)
		for price in _item_prices(name, items, invoice.document_date)
	}


def _item_prices(price_list, items, date):
	"""The list's Item Prices valid on `date`, latest start last, so it wins as ERPNext's does."""
	date = frappe.utils.getdate(date)
	prices = frappe.get_all(
		"Books Item Price",
		filters={"price_list": price_list, "item_code": ["in", items]},
		fields=["item_code", "uom", "price_list_rate", "valid_from", "valid_upto"],
	)
	valid = [
		price
		for price in prices
		if (not price.valid_from or price.valid_from <= date)
		and (not price.valid_upto or date <= price.valid_upto)
	]
	return sorted(valid, key=lambda price: price.valid_from or date.min)


def validate_price_list(invoice):
	"""Sales and quotes take enabled sales price lists, purchases enabled purchase price lists,
	in the company or the document currency.

	A return keeps its original's price list, as its rates come from the original.
	"""
	if not _uses_price_list(invoice) or invoice.get("return_against"):
		return
	name = price_list(invoice)
	side = "buying" if invoice.is_purchase else "selling"
	values = frappe.db.get_value("Books Price List", name, ["enabled", side, "currency"], as_dict=True)
	if not values.enabled:
		frappe.throw(_("Price List {0} is disabled.").format(name))
	if not values[side]:
		frappe.throw(
			_("Price List {0} is not for {1}.").format(
				name, _("Purchases" if invoice.is_purchase else "Sales")
			)
		)
	if values.currency not in (company_currency(), invoice.currency):
		frappe.throw(
			_("Price List {0} is in {1}, but this document is in {2}.").format(
				name, values.currency, invoice.currency
			)
		)


def standard_rate(row, rates):
	"""Return the row's standard rate per its unit from `standard_rates` in the invoice currency, or None.

	A rate per unit is not rounded: a gram of an item priced per kilogram costs less than a cent.
	"""
	return _unit_rate(row, rates) or None


def _unit_rate(row, rates):
	"""Prefer the price of the row's unit, then the stock unit's or the item rate times the conversion factor."""
	if row.uom and row.uom != row.stock_uom and (rate := rates.get((row.item_code, row.uom))):
		return as_decimal(rate)
	rate = rates.get((row.item_code, row.stock_uom)) or rates.get((row.item_code, None))
	return as_decimal(rate) * as_decimal(row.conversion_factor or 1) if rate else None


def pos_setting(fieldname):
	"""Read a POS setting from the POS profile in use, or from POS settings without one."""
	if profile := pos_profile():
		return frappe.db.get_value("Books POS Profile", profile, fieldname)
	return frappe.db.get_single_value("Books POS Settings", fieldname)


def _reset_row(row, applied):
	"""Undo what the row's rule set when it applied; the rule's type may have changed since."""
	price_type = applied.get(row_pricing_rule(row))
	row.pricing_rules = None
	if price_type == "Rate" and not row.is_manual_rate:
		row.price_list_rate = None
	elif price_type == "Discount Percentage":
		# Rows keep the percentage's amount per unit, which would discount on its own.
		row.discount_percentage = 0
		row.discount_amount = 0
	elif price_type == "Discount Amount":
		row.discount_amount = 0


def _apply_pricing(invoice, drop_invalid_coupons):
	if not _applies_pricing_rules(invoice):
		# A coupon's discount is a pricing rule, so the coupon would be used up for nothing.
		if invoice.get("coupon_code"):
			require_feature("enable_coupon_code")
			message = _("Coupons cannot be applied, as pricing rules do not apply to this invoice.")
			_reject_coupon(invoice, message, drop_invalid_coupons)
		return

	rows = list(invoice.items)
	if not rows:
		return
	order_value = sum_decimal(_row_value(row) for row in rows)
	coupons = _validated_coupon(invoice, order_value, drop_invalid_coupons)
	applied = _apply_best_rules(invoice, rows, coupons)
	_validate_coupon_application(invoice, coupons, {name for _item, name in applied}, drop_invalid_coupons)


def _apply_best_rules(invoice, rows, coupons):
	"""Apply each row's best rule, and each item's free row once; return the (item, rule name)s applied."""
	candidates = _candidate_rules(rows)
	totals = _rule_totals(rows, candidates)
	applied = {}
	for row in rows:
		rules = candidates[row.item_code, row.uom]
		rule = _best_rule(invoice, row.item_code, totals, rules, coupons)
		if rule:
			_apply_rule(invoice, row, rule)
			applied[row.item_code, rule.name] = rule
	for key, rule in applied.items():
		invoice.append(
			"pricing_rules",
			{"pricing_rule": rule.name, "item_code": key[0], "rate_or_discount": _price_type(rule)},
		)
		if rule.price_or_product_discount == "Product":
			_append_free_item(invoice, rule, totals[key].qty)
	return applied


def _rule_totals(rows, candidates):
	"""Sum, by (item, rule name), the quantity, stock quantity and amount of the item's rows in the
	rule's units. Rules match rows by unit, so the quantities share one unit."""
	totals = defaultdict(lambda: frappe._dict(qty=Decimal(0), stock_qty=Decimal(0), amount=Decimal(0)))
	for row in rows:
		for rule in candidates[row.item_code, row.uom]:
			total = totals[row.item_code, rule.name]
			total.qty += as_decimal(row.qty)
			total.stock_qty += as_decimal(row.stock_qty)
			total.amount += _row_value(row)
	return totals


def _apply_rule(invoice, row, rule):
	row.pricing_rules = json.dumps([rule.name])
	if rule.price_or_product_discount == "Price":
		_apply_price_discount(invoice, row, rule)


def coupon_uses(coupon):
	"""How many submitted sales use the coupon; returns give none back, cancelling does."""
	return frappe.db.count(
		"Books Sales Invoice", {"coupon_code": coupon, "docstatus": 1, "return_against": ["is", "not set"]}
	)


def update_coupon_usage(invoice, delta):
	name = invoice.get("coupon_code")
	if not name:
		return
	fields = ["name", "used", "maximum_use", "coupon_type", "customer"]
	coupon = frappe.db.get_value("Books Coupon Code", name, fields, as_dict=True, for_update=True)
	used = coupon.used + delta
	if used < 0:
		frappe.throw(_("Coupon {0} usage cannot drop below zero.").format(name))
	if delta > 0 and coupon.maximum_use and used > coupon.maximum_use:
		frappe.throw(_("Coupon {0} has reached its use limit.").format(name))
	# The coupon is locked now, so a gift card given to another customer since the sale was checked stops it.
	if delta > 0 and (error := _customer_error(invoice, coupon)):
		frappe.throw(error)
	frappe.db.set_value("Books Coupon Code", name, "used", used)


def _validated_coupon(invoice, order_value, drop_invalid):
	"""Return the invoice's coupon by its pricing rule, if it can apply."""
	name = invoice.get("coupon_code")
	coupon = name and frappe.db.get_value("Books Coupon Code", name, "*", as_dict=True)
	if not coupon:
		return {}
	if error := _coupon_error(invoice, coupon, order_value):
		_reject_coupon(invoice, error, drop_invalid)
		return {}
	return {coupon.pricing_rule: coupon}


def _coupon_error(invoice, coupon, order_value):
	"""Why the coupon cannot be used on the invoice, or None."""
	if not coupon.is_enabled:
		return _("Coupon {0} is disabled.").format(coupon.name)
	if error := _customer_error(invoice, coupon):
		return error
	if coupon.maximum_use and coupon.used >= coupon.maximum_use:
		return _("Coupon {0} has reached its use limit.").format(coupon.name)
	if not _within_limits(coupon, invoice.document_date, _in_company_currency(invoice, order_value)):
		return _("Coupon {0} is not valid for this invoice.").format(coupon.name)
	return None


def _customer_error(invoice, coupon):
	if coupon.coupon_type == "Gift Card" and coupon.customer != invoice.customer:
		return _("Gift card {0} is for another customer.").format(coupon.name)
	return None


def _reject_coupon(invoice, message, drop):
	"""Take the coupon off the invoice when dropping invalid coupons, else refuse the invoice."""
	if not drop:
		frappe.throw(message)
	invoice.coupon_code = None


def _candidate_rules(rows):
	"""Return enabled rules keyed by the (item, unit) they apply to; a row's unit is its transaction unit."""
	links = frappe.get_all(
		"Books Pricing Rule Item Code",
		filters={"item_code": ["in", list({row.item_code for row in rows})]},
		fields=["parent", "item_code", "uom"],
	)
	if not links:
		return defaultdict(list)
	rules = frappe.get_all(
		"Books Pricing Rule",
		filters={"name": ["in", list({link.parent for link in links})], "disable": 0},
		fields=["*"],
	)
	rules = {rule.name: rule for rule in rules}
	candidates = defaultdict(dict)
	for link in links:
		if link.parent in rules:
			candidates[link.item_code, link.uom][link.parent] = rules[link.parent]
	return defaultdict(list, {key: list(value.values()) for key, value in candidates.items()})


def _best_rule(invoice, item, totals, rules, coupons):
	"""Return the highest-priority rule whose `_rule_totals` for the item qualify."""
	rules = [
		rule
		for rule in rules
		if bool(rule.coupon_code_based) == (rule.name in coupons)
		and _qualifies(invoice, rule, totals[item, rule.name])
	]
	if not rules:
		return None
	rules.sort(key=lambda rule: int(rule.priority or 0), reverse=True)
	if len(rules) > 1 and rules[0].priority == rules[1].priority:
		frappe.throw(
			_("Pricing rules {0} and {1} have the same priority for item {2}.").format(
				rules[0].name, rules[1].name, item
			)
		)
	return rules[0]


def _qualifies(invoice, rule, total):
	"""The stock quantity and amount are within the rule's limits, and a product discount gives something."""
	amount = _in_company_currency(invoice, total.amount)
	return _within_limits(rule, invoice.document_date, amount, total.stock_qty) and (
		rule.price_or_product_discount == "Price" or _free_quantity(rule, total.qty) > 0
	)


def _row_value(row):
	"""The row's amount before its discount."""
	return as_decimal(row.price_list_rate) * as_decimal(row.qty)


def _in_company_currency(invoice, amount):
	return as_decimal(amount) * as_decimal(invoice.conversion_rate or 1)


def _apply_price_discount(invoice, row, rule):
	if rule.rate_or_discount == "Rate":
		# The rule rate is per the row's unit, which the rule matched, as the row's rate is.
		if not row.is_manual_rate:
			row.price_list_rate = in_invoice_currency(invoice, rule.rate)
	elif rule.rate_or_discount == "Discount Percentage":
		row.discount_percentage = rule.discount_percentage
	elif rule.rate_or_discount == "Discount Amount":
		# The rule takes its amount off each unit, at most the unit's rate, as ERPNext does.
		row.discount_percentage = 0
		discount = in_invoice_currency(invoice, rule.discount_amount)
		row.discount_amount = min(discount, as_decimal(row.price_list_rate))
	else:
		frappe.throw(_("Pricing rule {0} has no price discount type.").format(rule.name))


def _free_quantity(rule, quantity):
	"""Return the free quantity a product discount gives for `quantity` of its item, in the matched unit."""
	free_quantity = as_decimal(rule.free_qty)
	if rule.is_recursive:
		free_quantity *= quantity / as_decimal(rule.recurse_for)
	if rule.round_free_qty:
		rounding = {
			"floor": ROUND_FLOOR,
			"ceil": ROUND_CEILING,
			"round": ROUND_HALF_UP,
		}.get(rule.rounding_method, ROUND_HALF_UP)
		free_quantity = free_quantity.quantize(Decimal("1"), rounding=rounding)
	return free_quantity


def _append_free_item(invoice, rule, quantity):
	invoice.append(
		"items",
		{
			"item_code": rule.free_item,
			"uom": rule.free_item_uom,
			"qty": _free_quantity(rule, quantity),
			"price_list_rate": 0,
			"is_free_item": 1,
			"pricing_rules": json.dumps([rule.name]),
		},
	)


def _validate_coupon_application(invoice, coupons, applied_rules, drop_invalid):
	for rule_name, coupon in coupons.items():
		if rule_name not in applied_rules:
			message = _("Coupon {0} does not apply to any invoice item.").format(coupon.name)
			_reject_coupon(invoice, message, drop_invalid)


def _within_limits(record, date, amount, quantity=None):
	amount = as_decimal(amount)
	if quantity is not None:
		quantity = as_decimal(quantity)
		if as_decimal(record.min_qty) > 0 and quantity < as_decimal(record.min_qty):
			return False
		if as_decimal(record.max_qty) > 0 and quantity > as_decimal(record.max_qty):
			return False
	if as_decimal(record.min_amt) > 0 and amount < as_decimal(record.min_amt):
		return False
	if as_decimal(record.max_amt) > 0 and amount > as_decimal(record.max_amt):
		return False
	date = frappe.utils.getdate(date)
	return not (
		(record.valid_from and date < frappe.utils.getdate(record.valid_from))
		or (record.valid_upto and date > frappe.utils.getdate(record.valid_upto))
	)


def _applies_pricing_rules(invoice):
	"""Pricing rules are on, and the POS profile or settings of a POS invoice do not ignore them."""
	if not frappe.db.get_single_value("Books Accounting Settings", "enable_pricing_rule"):
		return False
	return not (invoice.get("is_pos") and pos_setting("ignore_pricing_rule"))


def validate_range(minimum, maximum, label, strict=False, message=None):
	minimum = as_decimal(minimum)
	maximum = as_decimal(maximum)
	if minimum < 0 or maximum < 0:
		frappe.throw(_("Pricing {0} limits cannot be negative.").format(label))
	if minimum and maximum and (minimum >= maximum if strict else minimum > maximum):
		frappe.throw(message or _("Minimum {0} must be less than maximum {0}.").format(label))


def validate_dates(valid_from, valid_to, message=None):
	if not (valid_from and valid_to):
		return
	if frappe.utils.getdate(valid_from) > frappe.utils.getdate(valid_to):
		frappe.throw(message or _("Valid From must be on or before Valid To."))
