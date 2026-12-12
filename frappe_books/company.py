"""The one Books Company, which the setup wizard makes; documents belong to it."""

import frappe
from frappe import _

# Books doctypes that belong to the one Books Company
COMPANY_DOCTYPES = (
	"Books Account",
	"Books Delivery Note",
	"Books Journal Entry",
	"Books Lead",
	"Books GL Entry",
	"Books Warehouse",
	"Books Loyalty Point Entry",
	"Books Loyalty Program",
	"Books Payment Entry",
	"Books POS Closing Entry",
	"Books POS Opening Entry",
	"Books POS Profile",
	"Books Pricing Rule",
	"Books Purchase Invoice",
	"Books Purchase Receipt",
	"Books Quotation",
	"Books Sales Invoice",
	"Books Serial No",
	"Books Stock Entry",
	"Books Stock Ledger Entry",
	"Books Item Tax Template",
	"Books Sales Taxes and Charges Template",
	"Books Purchase Taxes and Charges Template",
)


def default_company() -> str | None:
	return company_value("name")


def company_value(fieldname: str | list[str]):
	"""A value, or values, of the one Books Company."""
	return frappe.db.get_value("Books Company", {}, fieldname)


def set_company(doc, method=None):
	"""A new document belongs to the one company."""
	if not doc.get("company"):
		doc.company = default_company()


def save_company(values: dict):
	"""Make the one company from `values`, or update it when tests rerun the setup; its name stays."""
	name = default_company()
	company = frappe.get_doc("Books Company", name) if name else frappe.new_doc("Books Company")
	company.update(values)
	company.save(ignore_permissions=True)
	if not name:
		claim_records(company.name)
	return company


def claim_records(company):
	"""Give the company the records made before it, like the Stores location the install adds."""
	for doctype in COMPANY_DOCTYPES:
		frappe.db.set_value(
			doctype, {"company": ("is", "not set")}, "company", company, update_modified=False
		)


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
	if frappe.db.exists("Books GL Entry", {"is_cancelled": 0}):
		frappe.throw(message)
