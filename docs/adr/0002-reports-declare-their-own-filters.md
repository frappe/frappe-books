# Reports declare their own filters

The Stock Ledger and Stock Balance reports declare their filters in the frontend, and do not use Frappe's Report Filter rows. The accounts reports must keep their own filters, as the accounts team owns them. So a move of only the stock reports would give two ways to declare filters. Report Filter rows also cannot show a filter only when a feature is on, and they cannot declare a Dynamic Link filter. Only the option lists are duplicated, and that is not sufficient reason for the move.
