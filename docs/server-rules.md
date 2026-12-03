# Business rules on the server

The server owns every business rule of /books. The client shows what the server decides. A client check is only fast feedback, and the server must enforce the same rule with the same message.

This audit covers `frontend/models`, `frontend/src/utils`, `frontend/src/components`, `frontend/src/pages` and `frontend/reports`. Line numbers are for `origin/develop` where a change removed the code.

## Classes

- **a**: display only, for example formatting, layout or which button shows.
- **b**: a fast client check that mirrors a server rule.
- **c**: a rule that only the client enforces.
- **d**: the client computes a value that the server stores, or decides what the server must do.

## How the client tells the server about an edit

A preview sends `changed`: the fields that the user edited since the server last answered a preview (`src/frappe/document.ts:193`). The server decides what follows from these edits. Frappe's `/api/v2` `run_doc_method` gives `changed` only to a preview method that takes it.

## Audit

| Client file:line | Rule | Class | Outcome |
| --- | --- | --- | --- |
| `models/invoices/Invoice.ts:270` | A new party clears the party account, currency and exchange rate | d | Moved to `InvoiceController.clear_followers`. e94bde8a |
| `models/invoices/Invoice.ts:309` (`repriceRows`) | A new party, date, price list, currency or exchange rate prices rows again, except manual rows, free rows and returns | d | Moved to the server. e94bde8a |
| `models/invoices/Invoice.ts:64`, `Quotation.ts:59` | A new date fetches the exchange rate again | d | Moved to the server. e94bde8a |
| `models/invoices/Invoice.ts:288` | A new tax template replaces the tax rows | d | Moved to the server. e94bde8a |
| `models/invoices/Invoice.ts:49` | Payment and stock follow-ups take the server's default | b | Kept. The server sets them in `set_follow_up_defaults`. |
| `models/invoices/Invoice.ts:245` | A foreign currency needs an exchange rate | b | Kept. The server message is "Set an exchange rate from X to Y above zero". The field shows "is required". |
| `models/invoices/InvoiceItem.ts:102` | An edited item, unit, quantity or discount lets the server fill the fields that follow | d | Follow-up 1 |
| `models/invoices/InvoiceItem.ts:164` | An edited rate sets `is_manual_rate`. A new item or unit clears it. A new purchase item clears the batch. | d | Follow-up 1 |
| `models/invoices/InvoiceItem.ts:185` | A return row takes a negative quantity | b | Kept for the POS stock check. The server signs it again in `set_quantity_signs`. |
| `models/invoices/InvoiceItem.ts:211` | Transfer unit and batch quantity | b | Kept. The messages match `units.py` and `availability.py`. |
| `models/invoices/SalesInvoice.ts:133` | Ask before an automatic delivery of short stock | a | Kept. The server refuses short stock on submit. |
| `models/baseModels/PaymentEntry/PaymentEntry.ts:99`, `:154` | A new party, type, method or reference lets the server fill accounts, type and amount | d | Follow-up 1 |
| `models/baseModels/PaymentEntry/PaymentEntry.ts:131` | The write-off becomes one deduction, negative on a payment out | d | Follow-up 2 |
| `models/baseModels/PaymentEntry/PaymentEntryReference.ts:37` | A new invoice lets the server fill its amounts | d | Follow-up 1 |
| `models/baseModels/JournalEntry/JournalEntry.ts:55` | An empty row takes the amount that balances the entry | d | Follow-up 1. ERPNext also fills it in the form. The server refuses an unbalanced entry. |
| `models/baseModels/CouponCode/CouponCode.ts:30` | A coupon code made from its name | b | Kept. The server makes the same code in `set_coupon_code` when the code is empty. Follow-up 3. |
| `models/baseModels/PricingRule/PricingRule.ts:41` | Minimum below maximum, from date before to date | b | Kept. The messages match `books_pricing_rule.py`. |
| `models/baseModels/LoyaltyProgram/LoyaltyProgram.ts:34` | A check on the read-only used count, with a rule that the server did not have | c | The check is now on the maximum use, as the server checks it. 14d7efed |
| `models/baseModels/Item/Item.ts:110` | No negative rate, with its own message | b | Removed. Every non-negative field now shows Frappe's message (`src/frappe/document.ts:766`). 6bb30623 |
| `models/baseModels/Party/Party.ts:90`, `Lead.ts`, `Company.ts`, `SetupWizard.ts` | Email and phone | b | Kept. Frappe checks them on save. |
| `models/baseModels/SystemSettings/SystemSettings.ts:51` | Currency precision from 0 to 9 | b | Kept. The message matches. |
| `models/baseModels/CustomForm/CustomField.ts:43` | A fieldname that exists | b | Kept. The server checks it in `customization.py`. |
| `models/baseModels/Account/Account.ts:42`, `src/pages/ChartOfAccounts.vue:437` | A root account or a group with children cannot be deleted | b | Kept. The messages match `books_account.py`. |
| `src/pages/ChartOfAccounts.vue:572` | A new child account takes the parent's root type and account type | b | Kept. The server sets the same values. |
| `models/inventory/stockRows.ts:11` | Stock row refills | d | Follow-up 1 |
| `models/inventory/posStock.ts:49`, `src/utils/pos.ts:74` | POS stock and quantity checks | b | Kept. The server gives the shortfalls and refuses them on submit. |
| `src/utils/posCart.ts:95` | A cart quantity is above zero | b | Kept. The server refuses zero with "Item quantity cannot be zero". |
| `src/utils/posCart.ts:299` | The other quantity shows at once | b | Kept. The server works it out again. |
| `src/utils/posCart.ts:141` | A discount amount clears the percentage, and the other way | d | Follow-up 1. ERPNext also does it in the form. |
| `src/utils/posCart.ts:161` | Rate and discount limits | b | Kept. The messages match `invoice.py`. |
| `src/utils/posCart.ts:335` | A changed quantity lets the server pick serial numbers again | d | Follow-up 1 |
| `src/utils/posCart.ts:270`, `:322` | Serial number count, batch required | b | Kept. The messages match `stock.py`. |
| `src/utils/posCheckout.ts:112` | Tenders are complete. A refund and non-cash pay at most what is due. | b | Kept. The server checks them in `counter_payment_amounts` and `validate_payment_details`. |
| `src/utils/posDiscounts.ts:64` | Points available, redemption within the total | b | Kept. The messages match `loyalty.py`. |
| `src/utils/posSetup.ts:75` | Warn of missing POS settings | a | Kept. The server refuses a missing cash or write-off account where it uses it. |
| `src/utils/pos.ts:324`, `:339`, `src/components/POS/SelectedItemRow.vue:341` | Cart subtotal, discount and payable total | a | Kept as display. They repeat the server's `gross_amount` and `item_discount`. Follow-up 4. |
| `src/components/StatusPill.vue:55` | The paid amount of a Partly Paid invoice | a | Kept as display. The server stores the status. |
| `src/pages/POS/KeyboardModal.vue:139` | No negative value, percent up to 100, with messages of its own | b | Removed. The cart check gives the server's messages. c9dc698b |
| `src/pages/POS/ClosePOSShiftModal.vue:262` | The closing count starts from the opening count | d | Moved to the closing entry's preview. 7744de3c |
| `src/pages/POS/POS.vue:752` | A new sale keeps the last sale's customer | d | Each new sale starts for the server's POS customer, as in ERPNext. bd42014c |
| `src/pages/POS/POS.vue:799` | No new items on a return | a | Kept. The POS offers no item picker for a return. |
| `src/pages/POS/POS.vue:441` | Pay needs items and a customer | b | Kept. The server requires both. |
| `src/pages/POS/SavedInvoiceModal.vue:81` | Which sales the POS can still settle | a | Kept. A cancelled sale owes nothing, so the list never shows one. |
| `src/pages/POS/LoyaltyProgramModal.vue:113` | No negative points | b | Kept. The message matches. |
| `src/components/POS/CashCountTable.vue:32`, `MobileCashCount.vue:51` | A negative count becomes zero | b | Kept. The server refuses a negative count. |
| `src/pages/POS/ItemEnquiryModal.vue:154` | An enquiry's contact starts as the customer's mobile number | d | Follow-up 5 |
| `src/components/Controls/ExchangeRate.vue:136` | The rate from two amounts | a | Kept. It converts input. The server refuses a rate that is not above zero. |
| `src/pages/GetStarted.vue:114` | All tasks done hides Get Started | d | Follow-up 6 |
| `src/pages/CommonForm/CommonForm.vue:543`, `SetupWizard.vue`, `ImportWizard.vue` | Required fields and import file checks | b | Kept. Frappe checks them on save and import. |
| `src/components/Report/filterToolbar.ts:79` | The fiscal year of a date preset | b | Kept. It copies `periods.get_fiscal_year`. |
| `reports/AccountReport.ts:97`, `reports/Report.ts:154` | Report years start in 2000 | c | The server now refuses an earlier year. b32b72a7 |
| `reports/AccountReport.ts:122` | At least one period | b | Kept. The server refuses fewer. |
| `reports/GoodsAndServiceTax/gstExporter.ts:37` | Export needs a GSTIN | c | Kept. The browser makes the CSV. The server checks the JSON. Follow-up 7. |
| `reports/serverReport.ts:89` | Who can export a report | c | Kept. The browser makes the file from rows the user can read. Follow-up 7. |
| `src/components/Report/Mobile/MobileTree.ts:181`, `src/pages/Dashboard/Expenses.vue:68` | Phone group totals, dashboard total | a | Kept as display. Follow-up 4. |

Rows per class: a 8, b 26, c 4, d 17. A row can cover more than one place.

## Follow-ups

1. **Row and persistent refills.** A row edit, or a field that follows another until the user edits it, needs the server to know which values the user set. `changed` names only the edits since the last preview. For example, a payment's amount follows its allocations on every preview. A new server field, or `changed` for each row, can carry this. ERPNext also decides these refills in its form scripts.
2. **Payment write-off.** The form shows one write-off and stores it as a signed deduction. A server field for the write-off moves the sign to the server.
3. **Coupon code.** A coupon preview can make the code from the name, so the client formula goes.
4. **Display totals.** The server can serve the cart subtotal, the item discount and the phone report totals as virtual fields or report rows.
5. **Item enquiry contact.** Make `customer` a Link, and fetch `contact` from `customer.mobile_no` when it is empty.
6. **Get Started.** No save runs when records complete the tasks. The server needs a trigger to mark onboarding complete.
7. **Report export.** Make export files on the server, which checks `can_export` and the GSTIN.
