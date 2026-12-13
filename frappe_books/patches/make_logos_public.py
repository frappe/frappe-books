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
	# Frappe moves a file by its name alone, so one in a folder could take another's place.
	if not (is_image(file_url) and file_url == f"/private/files/{file_url.rsplit('/', 1)[-1]}"):
		return None
	files = _files_of(file_url)
	# Frappe updates every File of the same content hash, so one without a hash would take others with it.
	if not files or not all(file.content_hash and _is_logo_upload(file) for file in files):
		return None
	file = frappe.get_doc("File", files[0].name)
	file.is_private = 0
	try:
		file.save(ignore_permissions=True)
	except OSError, frappe.ValidationError:
		# The file is gone from storage, or must stay private; migrate goes on without it.
		return None
	return file.file_url


def _files_of(file_url):
	"""The private Files at `file_url`, then every other File of the same content, which Frappe makes public
	with them."""
	fields = ["name", "file_url", "content_hash", "attached_to_doctype"]
	files = frappe.get_all("File", {"file_url": file_url, "is_private": 1}, fields)
	# MariaDB compares case-insensitively, so match the stored URL exactly.
	files = [file for file in files if file.file_url == file_url]
	if hashes := {file.content_hash for file in files if file.content_hash}:
		names = [file.name for file in files]
		files += frappe.get_all(
			"File", {"content_hash": ("in", list(hashes)), "name": ("not in", names)}, fields
		)
	return files


def _is_logo_upload(file):
	return not file.attached_to_doctype or file.attached_to_doctype in LOGO_DOCTYPES
