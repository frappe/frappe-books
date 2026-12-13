"""Country-specific records and validation on the stable hosted schema."""

import re

import frappe
from frappe import _

from frappe_books.coa import ensure_account
from frappe_books.settings import company_country

INDIAN_STATES = {
	"01": "Jammu and Kashmir",
	"02": "Himachal Pradesh",
	"03": "Punjab",
	"04": "Chandigarh",
	"05": "Uttarakhand",
	"06": "Haryana",
	"07": "Delhi",
	"08": "Rajasthan",
	"09": "Uttar Pradesh",
	"10": "Bihar",
	"11": "Sikkim",
	"12": "Arunachal Pradesh",
	"13": "Nagaland",
	"14": "Manipur",
	"15": "Mizoram",
	"16": "Tripura",
	"17": "Meghalaya",
	"18": "Assam",
	"19": "West Bengal",
	"20": "Jharkhand",
	"21": "Odisha",
	"22": "Chhattisgarh",
	"23": "Madhya Pradesh",
	"24": "Gujarat",
	"26": "Dadra and Nagar Haveli and Daman and Diu",
	"27": "Maharashtra",
	"29": "Karnataka",
	"30": "Goa",
	"31": "Lakshadweep",
	"32": "Kerala",
	"33": "Tamil Nadu",
	"34": "Puducherry",
	"35": "Andaman and Nicobar Islands",
	"36": "Telangana",
	"37": "Andhra Pradesh",
	"38": "Ladakh",
	"97": "Other Territory",
}
# Former spellings an address may still hold, by the official name.
LEGACY_STATE_NAMES = {"Chattisgarh": "Chhattisgarh"}
GSTIN_PATTERN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")
GSTIN_CHARACTERS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
HSN_CODE_PATTERN = re.compile(r"[0-9]{4}|[0-9]{6}|[0-9]{8}")
GST_RATES = (28, 18, 12, 6, 5, 3, 0.25, 0)
# The seeded GST accounts are named after the GST head they hold.
GST_HEADS = ("CGST", "SGST", "IGST", "Exempt")
GST_GROUP = "Duties and Taxes"


def regional_account_names(country) -> tuple[str, ...]:
	"""The accounts `ensure_regional_records` makes for the country."""
	return (*GST_HEADS, GST_GROUP) if country == "India" else ()


def ensure_regional_records(country):
	if country != "India":
		return
	for account in GST_HEADS:
		ensure_account(account, GST_GROUP, "Liability", "Tax").db_set("gst_head", account)
	for tax_type, rates in {
		"GST": GST_RATES,
		"IGST": GST_RATES,
		"Exempt-GST": (0,),
		"Exempt-IGST": (0,),
	}.items():
		for rate in rates:
			name = f"{tax_type}-{rate}"
			if frappe.db.exists("Books Tax", name):
				continue
			frappe.get_doc(
				{
					"doctype": "Books Tax",
					"name": name,
					"details": _tax_details(tax_type, rate),
				}
			).insert(ignore_permissions=True)


def populate_address(address):
	address.address_display = ", ".join(
		str(value)
		for value in (
			address.address_line1,
			address.address_line2,
			address.city,
			address.state,
			address.country,
			address.postal_code,
		)
		if value
	)
	state = LEGACY_STATE_NAMES.get(address.state, address.state)
	if address.country == "India" and state in INDIAN_STATES.values():
		address.pos = state
	elif address.get("pos"):
		address.pos = None


def validate_gstin(gstin):
	gstin = (gstin or "").strip().upper()
	if (
		not GSTIN_PATTERN.fullmatch(gstin)
		or gstin[:2] not in INDIAN_STATES
		or gstin[-1] != gstin_check_digit(gstin)
	):
		frappe.throw(_("Enter a valid 15-character Indian GSTIN."))
	return gstin


def gstin_check_digit(gstin):
	"""The GSTIN's 15th character, from the first 14 by GSTN's base-36 checksum."""
	total = 0
	for index, character in enumerate(gstin[:14]):
		product = GSTIN_CHARACTERS.index(character) * (2 if index % 2 else 1)
		total += product // 36 + product % 36
	return GSTIN_CHARACTERS[(36 - total % 36) % 36]


def validate_hsn_codes(docs):
	"""Trim the codes. HSN/SAC is India's GST code, so only an Indian company's codes are checked."""
	for doc in docs:
		if doc.get("hsn_code"):
			doc.hsn_code = str(doc.hsn_code).strip()
	codes = [doc.hsn_code for doc in docs if doc.get("hsn_code")]
	invalid = [code for code in codes if not HSN_CODE_PATTERN.fullmatch(code)]
	if invalid and company_country() == "India":
		frappe.throw(_("HSN/SAC code must have 4, 6 or 8 digits."))


def _tax_details(tax_type, rate):
	if tax_type == "GST":
		return [
			{"account": "CGST", "rate": rate / 2},
			{"account": "SGST", "rate": rate / 2},
		]
	return [{"account": tax_type.split("-")[0], "rate": rate}]
