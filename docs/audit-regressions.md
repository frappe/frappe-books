# Audit regressions

A browser QA audit of `develop` found the bugs below. Each fix commit is in `c333a9c7..origin/develop`.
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
| Item tax template takes one account twice | 61d4796a | `dt/books_item_tax_template/test_books_item_tax_template.py::test_tax_account_cannot_repeat` |
| Loyalty program takes any account as its expense account | 1f8ac1ac | `py/tests/test_loyalty.py::test_expense_account_is_an_expense_ledger` |
| Shift close skips a mode of payment the shift did not open with | 65ef2a44 | `dt/books_pos_closing_entry/test_books_pos_closing_entry.py::test_a_method_the_shift_did_not_open_with_is_closed_too` |
| Stock unit takes a conversion factor other than 1 | a5632040 | `py/tests/test_units.py::test_item_conversions_need_one_positive_factor_per_unit` |
| Journal entry and payment amounts are stored unrounded | 32f1ab35 | `dt/books_journal_entry/test_books_journal_entry.py::test_save_rounds_amounts_to_currency_before_balancing` |
| Price list is neither for selling nor buying | 1717ecf3 | `py/tests/test_pricing.py::test_price_list_is_for_selling_or_buying` |
| Material transfer goes into the warehouse it leaves | b390f55d | `dt/books_stock_entry/test_books_stock_entry.py::test_transfer_row_moves_stock_to_another_warehouse` |
| Number series prefix takes naming pattern characters | 69d7c960 | `dt/books_number_series/test_books_number_series.py::test_rejects_prefix_with_naming_pattern_characters` |
| GSTR tax differs from the tax the invoice posts | 6c04372b | `py/tests/test_reports.py::test_tax_amounts_match_the_posted_tax` |
| Invoice bills what returns took back | 481c4a78 | `dt/books_delivery_note/test_books_delivery_note.py::test_invoices_bill_what_the_delivery_note_kept_after_its_returns` |
| Number series digits make names too long | e2842520 | `dt/books_number_series/test_books_number_series.py::test_names_must_fit_the_name_column` |
| Open shift that took payments can be cancelled | f855c378 | `dt/books_pos_closing_entry/test_books_pos_closing_entry.py::test_an_open_shift_that_took_payments_cannot_be_cancelled` |
| In-state sale to a party with no address shows as interstate | 4fe539fd | `py/tests/test_reports.py::test_in_state_tax_supplies_a_party_with_no_address_in_the_company_state` |
| GSTIN check digit is not checked, state code 97 is refused | bd454261 | `dt/books_customer/test_books_customer.py::test_gstin_needs_its_check_digit` |
| Exports have no GSTR-1 section | 9d1b716d | `py/tests/test_reports.py::test_exports_show_as_exports_with_or_without_igst`, `js/gstr.test.mjs::GSTR-1 lists exports and GSTR-2 unregistered suppliers as their own sections` |
| Invoice return goes back to one delivery note only | e35d737c | `py/tests/test_auto_transfer.py::test_return_takes_stock_back_to_each_delivery_note_that_shipped_it` |
| Invoice return of serial numbered items fails | ffb75cbb | `py/tests/test_auto_transfer.py::test_return_takes_back_the_serial_numbers_its_delivery_note_picked` |
| Consolidated column names only one end of its range | 51647d9f | `py/tests/test_reports.py::test_periods_count_back_from_the_until_date_and_keep_month_ends` |
| Bank name can be an account of the chart | 69c89805 | `dt/books_setup_wizard/test_books_setup_wizard.py::test_bank_name_cannot_be_another_account` |
| Return prints as an invoice | 5b5d26fb | `py/tests/test_printing.py::test_returns_print_as_notes_against_their_invoice` |
| Trial Balance takes a From Date after its To Date | 8d614a0d | `py/tests/test_reports.py::test_trial_balance_refuses_a_from_date_after_the_to_date` |
| Realised tax is short after a cancelled payment is paid again | fce54fec | `dt/books_payment_entry/test_books_payment_entry.py::test_realised_tax_adds_up_to_the_tax_when_a_cancelled_payment_is_paid_again` |
| Party type error names the internal doctype | 8e7fc705 | `dt/books_journal_entry/test_books_journal_entry.py::test_a_row_party_suits_its_account` |
| Ledger Closing adds a hidden opening | 269349a1 | `py/tests/test_reports.py::test_general_ledger_groups_by_reference_only_the_periods_documents` |
| Saved record is not in search right after the save | 1832ba22 | `py/tests/test_search.py::test_a_save_starts_the_index_queue_job_after_its_commit` |
| GSTR-2 has no section for unregistered suppliers | f41b2f7a | `py/tests/test_reports.py::test_purchases_from_unregistered_suppliers_show_as_b2bur`, `js/gstr.test.mjs::GSTR-1 lists exports and GSTR-2 unregistered suppliers as their own sections` |
| Invoice cancel names the delivery note, not the return | 0bf5eac6 | `py/tests/test_auto_transfer.py::test_invoice_cancel_names_its_return_before_the_return_delivery_note`. The check of 0d0c1575 now does this. A later refactor removed the check of 0bf5eac6, because it could not run. |
| Print has no place of supply or tax rate | 871d50df | `py/tests/test_printing.py::test_gst_invoice_prints_its_place_of_supply_and_tax_rates` |
| HSN/SAC takes 5 or 7 digits and is not trimmed | 41dfbf8e | `dt/books_item/test_books_item.py::test_hsn_code_has_4_6_or_8_digits_and_is_trimmed` |
| Account error names a row number on a single field | 9928c253 | `dt/books_mode_of_payment/test_books_mode_of_payment.py::test_account_suits_the_mode_type` |
| Billing Currency shows an INR placeholder | 643235be | `js/commerce-models.test.mjs::customer and supplier forms and lists show what they showed, without GST fields` |
| HSN/SAC shows under Inventory | 6ec3419f | `js/item-model.test.mjs::the Item form shows the fields, labels, placeholders and sections it showed` |
| New pricing rule has no discount scheme | 109ee052 | `ui/commerce-forms.spec.ts::a pricing rule shows the fields of its discount scheme` |
| Item price can be negative | 9dcdf543 | `py/tests/test_pricing.py::test_item_price_cannot_be_negative` |
| Delivery note print has no batch or serial numbers | 72b8602d | `py/tests/test_printing.py::test_delivery_note_prints_each_row_batch_and_serial_numbers` |
| Refund can be larger than the return owes | 9640ab8c | `py/tests/test_pos_payments.py::test_a_refund_cannot_pay_back_more_than_is_due` |
| Redeemed points print above the grand total | 1a0a377c | `py/tests/test_printing.py::test_receipt_prints_redeemed_points_below_the_grand_total_they_pay` |
| Receipts, stock entries and journal entries cannot print | 40a129d3 | `py/tests/test_printing.py::test_built_in_formats_render_receipts_stock_entries_and_journal_entries`, `ui/print-view.spec.ts::Print and Save as PDF stay off with no print template` |
| Quote skips pricing rules | ba8200cc | `py/tests/test_pricing.py::test_quote_applies_pricing_rules_as_its_invoice_does` |
| Discount Amount rule comes off the row, not each unit | ca076b52 | `py/tests/test_pricing.py::test_rule_discount_amount_is_per_unit_and_capped_at_the_unit_rate` |
| Rate below the smallest currency unit becomes 0 | 0d8cd1ab | `py/tests/test_units.py::test_a_rate_per_unit_below_a_cent_is_not_rounded_away` |
| Totals hide the discount after tax | 2613120a | `py/tests/test_pr_fixes.py::test_flat_discount_with_tax_matches_before_and_after_tax_postings` |
| Discount after tax is larger than the taxed row | f79ab131 | `py/tests/test_pr_fixes.py::test_a_discount_after_tax_takes_at_most_the_row_with_its_taxes` |
| New party currency keeps the old exchange rate | d738d0b0 | `py/tests/test_exchange_rate.py::test_a_new_party_currency_takes_its_rate_and_prices_again` |
| Return blocks an invoice cancel only after the prompt | 0d0c1575 | `py/tests/test_document_actions.py::test_a_return_blocks_cancelling_a_paid_invoice_before_its_payments_are_listed`, `js/invoice-cancel.test.mjs::a submitted return stops an invoice cancel with the server error, before the cancel prompt` |
| Zero-value invoice cannot be submitted | f4669511 | `py/tests/test_auto_transfer.py::test_a_zero_value_invoice_posts_no_ledger_entries_and_still_moves_stock` |
| Old realised taxes have no invoice link | 8c4ebfbd | `dt/books_payment_entry/test_books_payment_entry.py::test_patch_links_realised_taxes_saved_without_their_invoice` |
| Return row without a rate takes the rate of today | 1742d8c0 | `py/tests/test_invoice_returns.py::test_a_return_row_without_a_rate_takes_the_rate_it_was_sold_at` |
| Rates are stored with all their decimals | d888612c | `py/tests/test_units.py::test_invoice_row_rates_round_to_their_field_precision_before_they_are_stored`, `py/tests/test_units.py::test_transfer_row_rates_round_to_their_field_precision_before_they_are_stored`, `py/tests/test_auto_transfer.py::test_delivery_note_takes_the_invoice_discount_rounded_to_the_company_currency` |

## Client

| Bug | Fix | Test |
| --- | --- | --- |
| New date or exchange rate changes a return's rates | f4c695e7 | `js/invoice-models.test.mjs::a new date or exchange rate keeps a return's rates` |
| Delete from a direct link leaves the app | 8f1096c8 | `js/delete-prompt.test.mjs::deleting a record opened by link opens its list, else goes back`, `ui/shortcuts.spec.ts::deleting a record opened by link opens its list` |
| Enter in a link search keeps the old value | 62099cdd | `js/field-controls.test.mjs::a typed search lists the current value only after the options it matches`, `ui/link-controls.spec.ts::Enter picks the first match of the typed text, not the saved link` |
| Fuzzy match lists before the option that starts with the typed text | 7937bb35 | `js/search.test.mjs::a link option equal to or starting with the typed text comes before a fuzzy match`, `ui/link-controls.spec.ts::Enter picks the first match of the typed text, not the saved link` |
| List pagination is below the window | 9afdfe12 | `ui/desktop-shell.spec.ts::list pagination shows inside the window` |
| Display precision, print font and formats change after a failed save | 27016c99 | `js/settings-models.test.mjs::a failed System tab save leaves the display precision alone` |
| Cart keeps a quantity the server refuses | 836103ac | `js/pos-cart.test.mjs::a cart quantity the server refuses is restored` |
| Report print misses rows or columns after a reload | 5e329b78 | `js/report-print.test.mjs::the print view takes every row and column of a reloaded report` |
| Report link adds old filters, Back drops the user's | 7a1296a1 | `js/report-refresh.test.mjs::a link opens a report with only its own filters`, `js/report-refresh.test.mjs::a report shown again without a link keeps the filters the user set` |
| Older report run overwrites newer data | fca81cd1 | `js/report-refresh.test.mjs::a report run that answers after a newer one leaves its data`, `js/dashboard.test.mjs::a dashboard chart shows the period chosen last when an earlier one answers last` |
| Enter in a number filter does nothing | b25c0876 | `ui/report-filters.spec.ts::Enter in a number filter runs the report with it` |
| Settings close with unsaved changes and no prompt | 62b8fbab | `ui/settings-form.spec.ts::closing settings with unsaved changes asks to discard them` |
| Swapped exchange rate loses its precision | 77661206 | `js/number-controls.test.mjs::the exchange rate widget shows a swapped rate to the float precision` |
| Narrow window drops the open import | 4e515c8c | `ui/import-wizard.spec.ts::a narrow window keeps the open import` |
| Ctrl+Backspace in a field asks to delete the record | 0262fea5 | `js/shortcuts.test.mjs::Ctrl+Backspace edits a field and deletes the record outside one`, `ui/shortcuts.spec.ts::Ctrl+Backspace in a field deletes a word, not the record` |
| Reload drops unsaved edits with no prompt | a1ec08dc | `js/unsaved-edits.test.mjs::only edits not saved yet ask before the page unloads`, `ui/unsaved-edits.spec.ts::a form asks before unload only while it has unsaved edits` |
| Wrong link blanks the app | 55a98e44 | `ui/desktop-shell.spec.ts::a wrong link shows Not Found and keeps the sidebar`, `ui/print-view.spec.ts::a missing entry shows as not found` |
| `/edit/<Schema>/new` asks for a record called new | 670f4c36 | `js/frappe-doc.test.mjs::a form opened as new asks the server for no record`, `ui/desktop-shell.spec.ts::a new form at /edit/<schema>/new opens with no failed request` |
| Unreadable list shows No entries found | 42d5c5fb | `ui/list-access.spec.ts::a list the user may not read says so, with no failed request` |
| Submit toast shows one word per line | 924694d1 | `ui/journal-entry.spec.ts::the submit toast keeps its message on one or two lines` |
| All Payments list highlights a filtered payment list | a4edc033 | `js/sidebar-navigation.test.mjs::the list of all payments belongs to neither filtered payment list` |
| Page number box shows the typed page, not the page shown | ae429d3c | `js/field-controls.test.mjs::the page number box shows the page a typed number lands on` |
| Import template file has the schema name | 9242a51e | `ui/import-wizard.spec.ts::a template file takes its entry type label` |
| Phone picker lists Create before the matching records | 3ac0d61b | `ui/mobile-form.spec.ts::the link picker lists Create after the records that match` |
| Fully returned transfer offers Return | c4e6eac8 | `js/mapped-docs.test.mjs::a fully returned shipment does not offer a return` |
| Equity root has no icon, Expense root shows a rupee | 41a0cde9 | `js/currency-icons.test.mjs::each root account shows an icon of its root type, none a rupee` |
| Purchase invoice icon shows a rupee | ec8437fb | `js/currency-icons.test.mjs::only the GST menu of an Indian company shows a rupee icon` |
| Stock entry draft does not show as Draft | 2dda040c | `js/accounting-fixes.test.mjs::list and form statuses come from the stored status` |
| GSTR places are not in state code order | d88906a9 | `js/gstr.test.mjs::GSTR lists the places by GST state code` |
| Item quick form asks for the item code last | bd636310 | `js/item-model.test.mjs::the item quick form asks for the item code first` |
| Cart total before discounts has the wrong label | 4d9ad8ae | `ui/mobile-pos.spec.ts::the cart lists every amount between subtotal and grand total` |
| POS offers coupons when its profile ignores pricing rules | 835b7c87 | `js/pos-discounts.test.mjs::a profile that ignores pricing rules offers no coupons` |
| POS shortcut opens a dialog over another | b8638b08 | `js/pos-shortcuts.test.mjs::a shortcut opens no dialog over an open one` |
| Cart takes a negative rate or a discount out of range | 6340f442 | `js/pos-cart.test.mjs::a cart rate or discount the server refuses at save is refused as typed` |
| POS does not list a return to refund later | 61b0505d | `js/pos-invoice-pickers.test.mjs::the submitted tab lists sales still owed and returns still to refund` |
| Loyalty amount shows in the party currency | 907b8db8 | `js/invoice-models.test.mjs::amounts show in the party currency, base amounts in the company one` |
| Partly Paid counts redeemed points as paid | 8ce863e8 | `js/status-pill.test.mjs::a partly paid invoice does not count redeemed loyalty points as paid` |
| Error shows in a dialog and in a toast | 9525d5f5 | `js/error-dialog.test.mjs::an error shows in its dialog only, with no toast of its name` |
| Payment Entry list has no payment type | f9ef6f9b | `js/payment-model.test.mjs::the payment lists show, filter and open by party type` |
| Link error replaces the server's message | a4c4ec1f | `js/link-errors.test.mjs::another link error keeps the server's message` |
| Chart amounts fail with an invalid locale | 5c9d9cfd | `js/chart.test.mjs::chart amounts use Latin digits, and the default locale for an invalid one` |
| Fully returned transfer offers an invoice | 6faa9f73 | `js/stock-models.test.mjs::a fully returned shipment offers no invoice` |
| Untouched open shift dialog asks on reload | f4d2472b | `js/pos-shift.test.mjs::a new shift counts each cash denomination, with no edit to ask about on unload`, `ui/unsaved-edits.spec.ts::an untouched open shift dialog asks nothing before unload` |

## Parts without a test

- 4fe539fd: the new wording of the JSON export error.
- ba8200cc: the client hides the pricing rules table of a quote.
