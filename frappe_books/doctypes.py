"""Groups of Books doctypes that several modules treat alike."""

# Sales and purchase invoices: they post to the ledger, are paid, and move stock through a transfer.
INVOICE_DOCTYPES = ("Books Sales Invoice", "Books Purchase Invoice")
