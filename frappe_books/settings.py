import json
import re
from functools import cache

import frappe
from frappe import _
from frappe.utils import cstr, is_image

# Countries Books ships regional schemas for, by Frappe Country code
REGIONAL_CODES = {"in", "ch"}

# Feature switches the server enforces, by the settings that hold them.
FEATURES = {
	"enable_discounts_and_margin": "Books Accounting Settings",
	"enable_invoice_returns": "Books Accounting Settings",
	"enable_inventory": "Books Accounting Settings",
	"enable_lead": "Books Accounting Settings",
	"enable_loyalty_point_program": "Books Accounting Settings",
	"enable_coupon_code": "Books Accounting Settings",
	"enable_item_group": "Books Accounting Settings",
	"enable_price_list": "Books Accounting Settings",
	"enable_pricing_rule": "Books Accounting Settings",
	"enable_item_enquiry": "Books Accounting Settings",
	"enable_batches": "Books Inventory Settings",
	"enable_serial_number": "Books Inventory Settings",
	"enable_uom_conversions": "Books Inventory Settings",
	"enable_point_of_sale": "Books Inventory Settings",
}


HEX_COLOR = re.compile(r"^#[0-9A-Fa-f]{6}$")

# The Books Defaults terms each new document starts with.
DEFAULT_TERMS = {
	"Books Quotation": "sales_invoice_terms",
	"Books Sales Invoice": "sales_invoice_terms",
	"Books Purchase Invoice": "purchase_invoice_terms",
	"Books Delivery Note": "delivery_note_terms",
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


def require_features(doc, method=None):
	"""Reject a document that sets a field whose feature is off, as the Books app hides it then."""
	for fieldname, feature in feature_fields().get(doc.doctype, {}).items():
		if doc.get(fieldname):
			require_feature(feature)


@cache
def feature_fields() -> dict:
	"""The fields each doctype offers only while their feature is on, by fieldname; /books hides them too."""
	with open(frappe.get_app_path("frappe_books", "data", "feature_fields.json")) as file:
		return json.load(file)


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


def company_country() -> str | None:
	return frappe.db.get_single_value("System Settings", "country")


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
