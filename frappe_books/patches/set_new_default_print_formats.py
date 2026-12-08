from frappe_books.setup import set_default_print_formats


def execute():
	"""Give purchase receipts, stock movements and journal entries the print formats that now ship."""
	set_default_print_formats()
