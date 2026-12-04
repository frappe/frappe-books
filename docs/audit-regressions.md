# Audit regressions

A browser QA audit of `develop` found the bugs below. This list has only the fixes that `version-16` has, with the `version-16` commit and test of each fix.
Each test in this table fails when its fix is reversed.

Paths:

- `py/` is `frappe_books/`.
- `dt/` is `frappe_books/frappe_books/doctype/`.
- `js/` is `frontend/tests/`.
- `ui/` is `frontend/tests/ui/`.

Python tests check server rules. Node tests check client logic. Playwright specs check what only a browser shows: layout, keys, navigation and unload prompts.

## Server

| Bug | Fix | Test |
| --- | --- | --- |
| Loyalty program takes any account as its expense account | ce2a1e07 | `py/tests/test_loyalty.py::test_expense_account_is_an_expense_ledger` |
| Shift close skips a mode of payment the shift did not open with | c8b53543 | `dt/books_pos_closing_shift/test_books_pos_closing_shift.py::test_a_method_the_shift_did_not_open_with_is_closed_too` |
| Stock unit takes a conversion factor other than 1 | 88421cd3 | `py/tests/test_units.py::test_item_conversions_need_one_positive_factor_per_unit` |
| Journal entry and payment amounts are stored unrounded | 9292c08b | `dt/books_journal_entry/test_books_journal_entry.py::test_save_rounds_amounts_to_currency_before_balancing`, `dt/books_payment/test_books_payment.py::test_an_invoice_settles_by_the_rounded_amount_the_ledger_posts` |
| Price list is neither for selling nor buying | 1a4f530a | `py/tests/test_pricing.py::test_price_list_is_for_selling_or_buying` |
| Material transfer goes into the location it leaves | d7b2bb82 | `dt/books_stock_movement/test_books_stock_movement.py::test_transfer_row_moves_stock_to_another_location` |
| Number series prefix takes naming pattern characters | 3a27fd39 | `dt/books_number_series/test_books_number_series.py::test_rejects_prefix_with_naming_pattern_characters` |
| Invoice bills what returns took back | 076ba080 | `dt/books_shipment/test_books_shipment.py::test_invoices_bill_what_the_shipment_kept_after_its_returns` |
| Number series digits make names too long | ad99cc81 | `dt/books_number_series/test_books_number_series.py::test_names_must_fit_the_name_column` |
| Open shift that took payments can be cancelled | 99aa7aac | `dt/books_pos_closing_shift/test_books_pos_closing_shift.py::test_an_open_shift_that_took_payments_cannot_be_cancelled` |
| In-state sale to a party with no address shows as interstate | 4acec31e | `py/tests/test_reports.py::test_in_state_tax_supplies_a_party_with_no_address_in_the_company_state` |
| GSTIN check digit is not checked, state code 97 is refused | d6d2c63b | `dt/books_party/test_books_party.py::test_gstin_needs_its_check_digit` |
| Exports have no GSTR-1 section | 0631b931 | `py/tests/test_reports.py::test_exports_show_as_exports_with_or_without_igst`, `js/gstr.test.mjs::GSTR-1 lists exports and GSTR-2 unregistered suppliers as their own sections` |
| Invoice return goes back to one shipment only | e953fee1 | `py/tests/test_auto_transfer.py::test_return_takes_stock_back_to_each_shipment_that_shipped_it` |
| Invoice return of serial numbered items fails | ead4b9cd | `py/tests/test_auto_transfer.py::test_return_takes_back_the_serial_numbers_its_shipment_picked` |
| Consolidated column names only one end of its range | 90cded46 | `py/tests/test_reports.py::test_periods_count_back_from_the_until_date_and_keep_month_ends` |
| Bank name can be an account of the chart | 50b70eda | `dt/books_setup_wizard/test_books_setup_wizard.py::test_bank_name_cannot_be_another_account` |
| Return prints as an invoice | f87520a5 | `py/tests/test_printing.py::test_returns_print_as_notes_against_their_invoice` |
| Trial Balance takes a From Date after its To Date | 09746352 | `py/tests/test_reports.py::test_trial_balance_refuses_a_from_date_after_the_to_date` |
| Realised tax is short after a cancelled payment is paid again | 56bc476a | `dt/books_payment/test_books_payment.py::test_realised_tax_adds_up_to_the_tax_when_a_cancelled_payment_is_paid_again` |
| Ledger Closing adds a hidden opening | 45583fb2 | `py/tests/test_reports.py::test_general_ledger_groups_by_reference_only_the_periods_documents` |
| GSTR-2 has no section for unregistered suppliers | 52ca76cf | `py/tests/test_reports.py::test_purchases_from_unregistered_suppliers_show_as_b2bur`, `js/gstr.test.mjs::GSTR-1 lists exports and GSTR-2 unregistered suppliers as their own sections` |
| Invoice cancel names the shipment, not the return | e98bb689 | `py/tests/test_auto_transfer.py::test_invoice_cancel_names_its_return_before_the_return_shipment`. The check of 492f8848 now does this. A later refactor removed the check of e98bb689, because it could not run. |
| Print has no place of supply or tax rate | ce1c3cdd | `py/tests/test_printing.py::test_gst_invoice_prints_its_place_of_supply_and_tax_rates` |
| HSN/SAC takes 5 or 7 digits and is not trimmed | d2fac2ec | `dt/books_item/test_books_item.py::test_hsn_code_has_4_6_or_8_digits_and_is_trimmed` |
| Currency shows an INR placeholder | 11fba934 | `js/commerce-models.test.mjs::the party form and list show what they showed, without GST fields` |
| HSN/SAC shows under Inventory | a488b9f1 | `js/item-model.test.mjs::the Item form shows the fields, labels, placeholders and sections it showed` |
| New pricing rule has no discount scheme | 1b7751eb | `ui/commerce-forms.spec.ts::a pricing rule shows the fields of its discount scheme` |
| Item price can be negative | d58a6f5d | `py/tests/test_pricing.py::test_item_price_cannot_be_negative` |
| Shipment print has no batch or serial numbers | 36a4bc59 | `py/tests/test_printing.py::test_shipment_prints_each_row_batch_and_serial_numbers` |
| Refund can be larger than the return owes | b5a53dcd | `py/tests/test_pos_payments.py::test_a_refund_cannot_pay_back_more_than_is_due` |
| Print and Save as PDF stay on with no print template | b1b910d9 | `ui/print-view.spec.ts::Print and Save as PDF stay off with no print template` |
| Quote skips pricing rules | daf118d9 | `py/tests/test_pricing.py::test_quote_applies_pricing_rules_as_its_invoice_does` |
| Rate below the smallest currency unit becomes 0 | b746fc20 | `py/tests/test_units.py::test_a_rate_per_stock_unit_below_a_cent_is_not_rounded_away` |
| New party currency keeps the old exchange rate | 7227541b | `py/tests/test_exchange_rate.py::test_a_new_party_currency_takes_its_rate_and_prices_again` |
| Return blocks an invoice cancel only after the prompt | 492f8848 | `py/tests/test_document_actions.py::test_a_return_blocks_cancelling_a_paid_invoice_before_its_payments_are_listed`, `js/invoice-cancel.test.mjs::a submitted return stops an invoice cancel with the server error, before the cancel prompt` |
| Zero-value invoice cannot be submitted | 3d686d47 | `py/tests/test_auto_transfer.py::test_a_zero_value_invoice_posts_no_ledger_entries_and_still_moves_stock` |
| Old realised taxes have no invoice link | f476878d | `dt/books_payment/test_books_payment.py::test_patch_links_realised_taxes_saved_without_their_invoice` |
| Return row without a rate takes the rate of today | ce201d39 | `py/tests/test_invoice_returns.py::test_a_return_row_without_a_rate_takes_the_rate_it_was_sold_at` |
| Rates are stored with all their decimals | 66aebf8e | `py/tests/test_units.py::test_invoice_row_rate_rounds_to_its_field_precision_before_it_is_stored`, `py/tests/test_units.py::test_transfer_row_rate_rounds_to_its_field_precision_before_it_is_stored` |
| Shipment takes the invoice row discount in the invoice currency | 923afad2 | `py/tests/test_auto_transfer.py::test_shipment_takes_the_invoice_discount_rounded_to_the_company_currency` |

## Client

| Bug | Fix | Test |
| --- | --- | --- |
| New date or exchange rate changes a return's rates | 5b59ffa4 | `js/invoice-models.test.mjs::a new date or exchange rate keeps a return's rates` |
| Delete from a direct link leaves the app | 1e261a04 | `js/delete-prompt.test.mjs::deleting a record opened by link opens its list, else goes back`, `ui/shortcuts.spec.ts::deleting a record opened by link opens its list` |
| Enter in a link search keeps the old value | 3b088519 | `js/field-controls.test.mjs::a typed search lists the current value only after the options it matches`, `ui/link-controls.spec.ts::Enter picks the first match of the typed text, not the saved link` |
| Fuzzy match lists before the option that starts with the typed text | 1579889f | `js/search.test.mjs::a link option equal to or starting with the typed text comes before a fuzzy match` |
| Display precision, print font and formats change after a failed save | 0bff0127 | `js/settings-models.test.mjs::a failed System tab save leaves the display precision alone` |
| Cart keeps a quantity the server refuses | 218cf48d | `js/pos-cart.test.mjs::a cart quantity the server refuses is restored` |
| Report print misses rows or columns after a reload | a0ebc76d | `js/report-print.test.mjs::the print view takes every row and column of a reloaded report` |
| Report link adds old filters, Back drops the user's | c26f3edd | `js/report-refresh.test.mjs::a link opens a report with only its own filters`, `js/report-refresh.test.mjs::a report shown again without a link keeps the filters the user set` |
| Older report run overwrites newer data | 7a5809a4 | `js/report-refresh.test.mjs::a report run that answers after a newer one leaves its data`, `js/dashboard.test.mjs::a dashboard chart shows the period chosen last when an earlier one answers last` |
| Enter in a number filter does nothing | fbdddba6 | `ui/report-filters.spec.ts::Enter in a number filter runs the report with it` |
| Settings close with unsaved changes and no prompt | 7c8e57e7 | `ui/settings-form.spec.ts::closing settings with unsaved changes asks to discard them` |
| Swapped exchange rate loses its precision | 212db71a | `js/number-controls.test.mjs::the exchange rate widget shows a swapped rate to the float precision` |
| Narrow window drops the open import | fccca394 | `ui/import-wizard.spec.ts::a narrow window keeps the open import` |
| Ctrl+Backspace in a field asks to delete the record | f3b51430 | `js/shortcuts.test.mjs::Ctrl+Backspace edits a field and deletes the record outside one`, `ui/shortcuts.spec.ts::Ctrl+Backspace in a field deletes a word, not the record` |
| Reload drops unsaved edits with no prompt | 253dba9b | `js/unsaved-edits.test.mjs::only edits not saved yet ask before the page unloads`, `ui/unsaved-edits.spec.ts::a form asks before unload only while it has unsaved edits` |
| Wrong link blanks the app | 0c1b505d | `ui/desktop-shell.spec.ts::a wrong link shows Not Found and keeps the sidebar`, `ui/print-view.spec.ts::a missing entry shows as not found` |
| `/edit/<Schema>/new` asks for a record called new | 327629e1 | `js/frappe-doc.test.mjs::a form opened as new asks the server for no record`, `ui/desktop-shell.spec.ts::a new form at /edit/<schema>/new opens with no failed request` |
| Unreadable list shows No entries found | 479af564 | `ui/list-access.spec.ts::a list the user may not read says so, with no failed request` |
| Submit toast shows one word per line | 61b65381 | `ui/journal-entry.spec.ts::the submit toast keeps its message on one or two lines` |
| All Payments list highlights a filtered payment list | 6d17db97 | `js/sidebar-navigation.test.mjs::the list of all payments belongs to neither filtered payment list` |
| Page number box shows the typed page, not the page shown | 513d6ec3 | `js/field-controls.test.mjs::the page number box shows the page a typed number lands on` |
| Import template file has the schema name | 40b53c0f | `ui/import-wizard.spec.ts::a template file takes its entry type label` |
| Phone picker lists Create before the matching records | dd1e3a47 | `ui/mobile-form.spec.ts::the link picker lists Create after the records that match` |
| Return of a fully returned transfer fails with no message | 62b2e308 | `js/mapped-docs.test.mjs::a mapped document action shows the mapper's error` |
| Equity root has no icon, Expense root shows a rupee | becb8730 | `js/currency-icons.test.mjs::each root account shows an icon of its root type, none a rupee` |
| Purchase invoice icon shows a rupee | f62e9e88 | `js/currency-icons.test.mjs::only the GST menu of an Indian company shows a rupee icon` |
| GSTR places are not in state code order | 84475681 | `js/gstr.test.mjs::GSTR lists the places by GST state code` |
| POS offers coupons when its profile ignores pricing rules | 28dbfb02 | `js/pos-discounts.test.mjs::a profile that ignores pricing rules offers no coupons` |
| POS shortcut opens a dialog over another | 4b84830d | `js/pos-shortcuts.test.mjs::a shortcut opens no dialog over an open one` |
| Cart takes a negative rate or a discount out of range | 9fc45da6 | `js/pos-cart.test.mjs::a cart rate or discount the server refuses at save is refused as typed` |
| POS does not list a return to refund later | b3d809b1 | `js/pos-invoice-pickers.test.mjs::the submitted tab lists sales still owed and returns still to refund`, `py/tests/test_pos_payments.py::test_a_return_submitted_without_refund_is_refunded_later` |
| Error shows in a dialog and in a toast | 4285ae81 | `js/error-dialog.test.mjs::an error shows in its dialog only, with no toast of its name` |
| Payment list has no payment type | d61fd5cb | `js/payment-model.test.mjs::the payment lists show, filter and open as they did` |
| Link error replaces the server's message | 6811f41b | `js/link-errors.test.mjs::another link error keeps the server's message` |
| Chart amounts fail with an invalid locale | d3f9751e | `js/chart.test.mjs::chart amounts use Latin digits, and the default locale for an invalid one` |
| Untouched open shift dialog asks on reload | cc175f31 | `js/pos-shift.test.mjs::a new shift starts with its defaults, with no edit to ask about on unload`, `ui/unsaved-edits.spec.ts::an untouched open shift dialog asks nothing before unload` |
