import frappe
from frappe.utils import is_image

LOGO_DOCTYPES = ("Books Print Settings", "Books Setup Wizard")


def execute():
	"""Make each logo uploaded as a private file public, since prints show only a public logo."""
	logos = {doctype: frappe.db.get_single_value(doctype, "logo") for doctype in LOGO_DOCTYPES}
	for file_url in {logo for logo in logos.values() if logo}:
		if not (public_url := make_public(file_url)):
			continue
		for doctype, logo in logos.items():
			if logo == file_url:
				frappe.db.set_single_value(doctype, "logo", public_url)


def make_public(file_url):
	"""The new URL of the private image File at `file_url`, made public, else None. Only an image whose Files
	were all uploaded as a logo, or are attached to nothing, is made public: one that another document is
	attached to keeps its privacy."""
	if not (is_image(file_url) and file_url.startswith("/private/files/")):
		return None
	files = frappe.get_all(
		"File", {"file_url": file_url, "is_private": 1}, ["name", "file_url", "attached_to_doctype"]
	)
	# MariaDB compares case-insensitively, so match the stored URL exactly.
	files = [file for file in files if file.file_url == file_url]
	if not files or not all(_is_logo_upload(file) for file in files):
		return None
	file = frappe.get_doc("File", files[0].name)
	file.is_private = 0
	try:
		file.save(ignore_permissions=True)
	except OSError, frappe.ValidationError:
		# The file is gone from storage, or must stay private; migrate goes on without it.
		return None
	return file.file_url


def _is_logo_upload(file):
	return not file.attached_to_doctype or file.attached_to_doctype in LOGO_DOCTYPES
