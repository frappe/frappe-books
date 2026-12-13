import re

import frappe
from frappe import _
from frappe.utils import add_days, add_years, cstr, getdate, is_image

HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")

# Countries Books ships regional schemas for, by Frappe Country code
REGIONAL_CODES = {"in", "ch"}

# Feature switches the server enforces, by the settings that hold them.
FEATURES = {
	"enable_discounting": "Books Accounting Settings",
	"enable_invoice_returns": "Books Accounting Settings",
	"enable_inventory": "Books Accounting Settings",
	"enable_lead": "Books Accounting Settings",
	"enable_loyalty_program": "Books Accounting Settings",
	"enable_coupon_code": "Books Accounting Settings",
	"enableitem_group": "Books Accounting Settings",
	"enable_price_list": "Books Accounting Settings",
	"enable_pricing_rule": "Books Accounting Settings",
	"enable_item_enquiry": "Books Accounting Settings",
	"enable_batches": "Books Inventory Settings",
	"enable_serial_number": "Books Inventory Settings",
	"enable_uom_conversions": "Books Inventory Settings",
	"enable_point_of_sale": "Books Inventory Settings",
}


# The Books Defaults terms each new document starts with.
DEFAULT_TERMS = {
	"Books Sales Quote": "sales_invoice_terms",
	"Books Sales Invoice": "sales_invoice_terms",
	"Books Purchase Invoice": "purchase_invoice_terms",
	"Books Shipment": "shipment_terms",
	"Books Purchase Receipt": "purchase_receipt_terms",
}


def set_default_terms(doc):
	"""Start a new document with its Books Defaults terms, unless the caller sent terms."""
	if doc.is_new() and doc.get("terms") is None:
		doc.terms = frappe.db.get_single_value("Books Defaults", DEFAULT_TERMS[doc.doctype])


def require_feature(fieldname):
	"""Reject using a feature that is switched off, as the Books app hides it then."""
	settings = FEATURES[fieldname]
	if not frappe.db.get_single_value(settings, fieldname):
		label = _(frappe.get_meta(settings).get_label(fieldname))
		frappe.throw(_("{0} is turned off in {1}.").format(label, _(settings)))


def require_features(doc, features):
	"""Reject a document that sets a field, as `{fieldname: feature}`, whose feature is off."""
	for fieldname, feature in features.items():
		if doc.get(fieldname):
			require_feature(feature)


def validate_one_way_switches(doc, fieldnames):
	"""Reject turning off a feature that stays on once enabled."""
	before = doc.get_doc_before_save()
	for fieldname in fieldnames:
		if before and before.get(fieldname) and not doc.get(fieldname):
			frappe.throw(_("{0} cannot be disabled once enabled.").format(_(doc.meta.get_label(fieldname))))


def validate_colors(doc):
	"""Colour fields hold a hex colour, as the Books colour picker sets them."""
	for df in doc.meta.get("fields", {"fieldtype": "Color"}):
		value = doc.get(df.fieldname)
		if value and doc.has_value_changed(df.fieldname) and not HEX_COLOR.match(value):
			frappe.throw(_("{0} must be a colour such as #112B42, not {1}.").format(_(df.label), value))


def validate_logo(doc):
	"""Every print user loads the logo, so it is a public image someone uploaded."""
	if doc.logo and doc.has_value_changed("logo") and not is_public_image(doc.logo):
		frappe.throw(_("{0} must be an uploaded public image.").format(_(doc.meta.get_label("logo"))))


def is_public_image(file_url: str | None) -> bool:
	"""An image uploaded to the site's public files, not a link to a remote one."""
	return (
		is_image(file_url)
		and file_url.startswith("/files/")
		# MariaDB compares case-insensitively, so match the stored URL exactly.
		and file_url in frappe.get_all("File", {"file_url": file_url, "is_private": 0}, pluck="file_url")
	)


def validate_fiscal_year(start, end):
	"""A fiscal year ends after it starts, at most a year later, as ERPNext's Fiscal Year does."""
	if not start or not end:
		return
	start, end = getdate(start), getdate(end)
	if end <= start:
		frappe.throw(_("Fiscal Year End Date must be after Fiscal Year Start Date."))
	if end > add_days(add_years(start, 1), -1):
		frappe.throw(_("A fiscal year cannot be longer than one year."))


def company_country() -> str | None:
	return frappe.db.get_single_value("System Settings", "country")


def validate_company_change(settings, method=None):
	"""System Settings holds the company currency and country, which cannot change while the ledger has
	live entries, as in ERPNext."""
	_validate_unchanged(
		settings,
		"currency",
		_(
			"Cannot change company's default currency, because there are existing transactions. "
			"Transactions must be cancelled to change the default currency."
		),
	)
	_validate_unchanged(
		settings,
		"country",
		_(
			"Cannot change company's country, because there are existing transactions. "
			"Transactions must be cancelled to change the country."
		),
	)


def _validate_unchanged(settings, fieldname, message):
	"""A blank value cannot be set either."""
	before = settings.get_doc_before_save()
	if not before or (before.get(fieldname) or None) == (settings.get(fieldname) or None):
		return
	if frappe.db.exists("Books Ledger Entry", {"reverted": 0}):
		frappe.throw(message)


def regional_code() -> str:
	"""The regional schema code /books loads for the company country, or "-" for none."""
	country = company_country()
	code = country and frappe.db.get_value("Country", country, "code")
	return code if code in REGIONAL_CODES else "-"


def update_frappe_settings(doctype, values):
	"""Save the changed values of a Frappe settings single only, so saves that change none need no right to it."""
	settings = frappe.get_single(doctype)
	changed = {
		fieldname: value
		for fieldname, value in values.items()
		if cstr(settings.get(fieldname)) != cstr(value)
	}
	if changed:
		settings.check_permission("write")
		settings.update(changed)
		settings.save()
