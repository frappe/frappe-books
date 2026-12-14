# Business rules on the server

The server owns every business rule of /books. The client shows what the server decides. A client check is only fast feedback, and the server must enforce the same rule with the same message.

This audit covers `frontend/models`, `frontend/src/utils`, `frontend/src/components`, `frontend/src/pages` and `frontend/reports`. A line number points to the code as it is now. For code that a change removed, it points to the code before the commit in the Outcome column.

## Classes

- **a**: display only, for example formatting, layout or which button shows. Nothing that the server stores depends on it.
- **b**: a fast client check or value that mirrors a server rule. The server enforces the same rule.
- **c**: a rule that only the client enforces.
- **d**: the client computes a value that the server stores, or decides what the server must do.

## How the client tells the server about an edit

A preview sends `changed`: the fields that the user edited since the server last answered a preview (`src/frappe/preview.ts:194`). A row field goes as `table.row.field`. The server decides what follows from each edit (`frappe_books/preview.py`). Frappe's `/api/v2` `run_doc_method` gives `changed` only to a preview method that takes it.

The client keeps one generic fact: a value that it sent empty and that the server filled stays the server's until the user edits it (`src/frappe/preview.ts:233`). Later previews send that value empty, so the server fills it again. The client does not know which fields these are. The server decides it with each answer.

## Audit

| Client file:line | Rule | Class | Outcome |
| --- | --- | --- | --- |
| `models/invoices/Invoice.ts:270` | A new party clears the party account, currency and exchange rate | d | Moved to the invoice preview. e94bde8a |
| `models/invoices/Invoice.ts:309` (`repriceRows`) | A new party, date, price list, currency or exchange rate prices rows again, except manual rows, free rows and returns | d | Moved to the server. e94bde8a |
| `models/invoices/Invoice.ts:64`, `Quotation.ts:59` | A new date fetches the exchange rate again | d | Moved to the server. e94bde8a |
| `models/invoices/Invoice.ts:288` | A new tax template replaces the tax rows | d | Moved to the server. e94bde8a |
| `models/invoices/Invoice.ts:49` | Payment and stock follow-ups have no client default | b | Kept. The list only says that these checks have no client default. The server decides their value in `set_follow_up_defaults`. |
| `models/invoices/Invoice.ts:245` | A foreign currency needs an exchange rate | b | Kept. The server refuses a missing rate with "Set an exchange rate from X to Y above zero". The field shows "is required". |
| `models/invoices/InvoiceItem.ts:102` | An edited item, unit, quantity or discount lets the server fill the fields that follow | d | Moved to `ROW_FOLLOWS` in the invoice preview. 0cc4d652 |
| `models/invoices/InvoiceItem.ts:164` | A typed rate sets `is_manual_rate`. A new item or unit clears it. A new purchase item clears the batch. | d | Moved to the invoice preview. 0cc4d652 |
| `models/invoices/InvoiceItem.ts:185` | A return row takes a negative quantity | d | Removed. The server signs it in `set_quantity_signs`. The cart skips its stock check for a return. 0cc4d652 |
| `models/invoices/InvoiceItem.ts:159` | Transfer unit and batch quantity | b | Kept. The messages match `units.py` and `availability.py`. |
| `models/invoices/TaxesAndCharges.ts:40` | A new tax type or rate clears the tax amount | d | Moved to `TAX_FOLLOWS` in the invoice preview. A template row now drops an amount that its type does not take. 0cc4d652, fbbf5088 |
| `models/invoices/SalesInvoice.ts:137` | Ask before an automatic delivery of short stock | a | Kept. It only asks. The server refuses short stock on submit. |
| `models/baseModels/PaymentEntry/PaymentEntry.ts:99`, `:154` | A new party, type, mode or reference lets the server fill accounts, type and amount | d | Moved to the payment preview. 77203491 |
| `models/baseModels/PaymentEntry/PaymentEntry.ts:131` | The write-off becomes a deduction, negative on a payment out | d | The server signs a typed write-off by the payment type. The form keeps one positive deduction (`PaymentEntry.ts:120`). 77203491 |
| `models/baseModels/PaymentEntry/PaymentEntryReference.ts:37` | A new invoice lets the server fill its amounts | d | Moved to the payment preview. 77203491 |
| `models/baseModels/JournalEntry/JournalEntry.ts:55` | An empty row takes the amount that balances the entry | d | Moved to the journal entry preview. 239b8bcc |
| `models/baseModels/CouponCode/CouponCode.ts:30` | A coupon code made from its name | d | Moved to a coupon preview. 19fe23e9 |
| `models/baseModels/ItemPrice/ItemPrice.ts:31`, `PricingRuleItemCode.ts:10` | A new item gives its unit | d | Moved to the item price and pricing rule previews. 7b4efb35 |
| `models/inventory/stockRows.ts:11` | Stock row refills | d | Moved to the stock entry, delivery note and receipt previews. 8ce8e3b8 |
| `src/frappe/document.ts:126` | Each model lists the fields that an edit fills again | d | Removed. 9abd2314 |
| `models/baseModels/PricingRule/PricingRule.ts:41` | Minimum below maximum, from date before to date | b | Kept. The messages match `books_pricing_rule.py`. |
| `models/baseModels/LoyaltyProgram/LoyaltyProgram.ts:34` | A check on the read-only used count, with a rule that the server did not have | c | The check is now on the maximum use, as the server checks it. 14d7efed |
| `models/baseModels/Item/Item.ts:110` | No negative rate, with its own message | b | Removed. Every non-negative field now shows Frappe's message. 6bb30623 |
| `models/baseModels/Party/Party.ts:90`, `Lead.ts`, `Company.ts`, `SetupWizard.ts` | Email and phone | b | Kept. Frappe checks them on save. |
| `models/baseModels/SystemSettings/SystemSettings.ts:51` | Currency precision from 0 to 9 | b | Kept. The message matches. |
| `models/baseModels/CustomForm/CustomField.ts:43` | A fieldname that exists | b | Kept. The server checks it in `customization.py`. |
| `models/baseModels/Account/Account.ts:42`, `src/pages/ChartOfAccounts.vue:437` | A root account or a group with children cannot be deleted | b | Kept. The messages match `books_account.py`. |
| `src/pages/ChartOfAccounts.vue:572` | A new child account takes the parent's root type and account type | d | Removed. The server sets both from the parent. 85040b88 |
| `models/inventory/posStock.ts:49`, `src/utils/pos.ts:74` | POS stock and quantity checks | b | Kept. The server gives the shortfalls and refuses them on submit. |
| `src/utils/posItemSearch.ts:122` | A scale barcode's layout, its item and its weight in kilograms or units | d | Moved to `frappe_books.inventory.barcodes.scan_barcode`, which the POS and the form scanner call, as ERPNext reads scans on the server. fc9d9b43 |
| `src/utils/posCart.ts:95` | A cart quantity is above zero | b | Kept. The server refuses zero with "Item quantity cannot be zero", and a negative quantity outside a return with the same message as the cart. |
| `src/utils/posCart.ts:426` | The other quantity shows at once | b | Kept, so the cart shows it at once. The edit goes in `changed`, and the server works the other quantity out again. |
| `src/utils/posCart.ts:151` | A discount amount clears the percentage, and the other way | d | Moved to `ROW_FOLLOWS`, as ERPNext keeps one of the two. 0cc4d652 |
| `src/utils/posCart.ts:156`, `:460` | Rate and discount limits, stock of an edited row | b | Moved to the sales invoice preview: a cart edit previews with `check_row`, and the server refuses the row's rate, discount and stock as its save would. One request fills and checks the edit. |
| `src/utils/posCart.ts:335`, `:133` | A changed quantity or unit lets the server pick serial numbers again | d | Moved to the sales invoice preview. 0cc4d652 |
| `src/utils/posCart.ts:398` | Serial number count | b | Kept. The message matches `serial_numbers.py`. |
| `src/utils/posCart.ts:265` | Batch required | b | Moved to the sales invoice preview's `check_row`. The cart still refuses picking no batch. |
| `src/utils/posCheckout.ts:112` | Tenders are complete. A refund and non-cash pay at most what is due. | b | Kept. The server checks them in `counter_payment_amounts` and `validate_payment_details`. |
| `src/utils/posDiscounts.ts:64` | Points available, redemption within the total. The dialog's points set the redeem check. | b | Kept. The messages match `loyalty.py`, which refuses a redeem check without points. |
| `src/utils/posSetup.ts:75` | Warn of missing POS settings | a | Kept. It only warns. The server refuses a missing cash or write-off account where it uses it. |
| `src/utils/pos.ts:324`, `:339`, `:421` | Cart subtotal, discount, payable total and row amount before discount | d | The server gives them as hidden virtual fields: `gross_total`, `total_discount`, `payable_amount` and the row's `gross_amount`. 2fe78d0b |
| `src/utils/pos.ts:329` | The Pay button takes what a submitted sale still owes, else its payable total | a | Kept. It picks one of two server values. |
| `src/components/StatusPill.vue:55` | The paid amount of a Partly Paid invoice | a | Kept. It subtracts stored server values for the label. The server stores the status. |
| `src/pages/POS/KeyboardModal.vue:139` | No negative value, percent up to 100, with messages of its own | b | Removed. The cart check gives the server's messages. c9dc698b |
| `src/pages/POS/ClosePOSShiftModal.vue:262` | The closing count starts from the opening count | d | Moved to the closing entry's preview. 7744de3c |
| `src/pages/POS/POS.vue:752` | A new sale keeps the last sale's customer | d | Each new sale starts for the server's POS customer, as in ERPNext. bd42014c |
| `src/pages/POS/POS.vue:799` | No new items on a return | a | Kept. The POS offers no item picker for a return. |
| `src/pages/POS/POS.vue:441` | Pay needs items and a customer | b | Kept. The server requires both. |
| `src/pages/POS/SavedInvoiceModal.vue:81` | Which sales the POS can still settle | a | Kept. A cancelled sale owes nothing, so the list never shows one. |
| `src/pages/POS/LoyaltyProgramModal.vue:113` | No negative points | b | Kept. The message matches. |
| `src/components/POS/CashCountTable.vue:32`, `MobileCashCount.vue:51` | The count stepper stops at zero | a | Kept. It is the control's floor. The server refuses a negative count. |
| `src/pages/POS/ItemEnquiryModal.vue:154` | An enquiry's contact starts as the customer's mobile number | d | Moved to the item enquiry's save and preview. c788fc49 |
| `src/components/Controls/ExchangeRate.vue:119` | The rate from two amounts | a | Kept. It converts the input. The server refuses a rate that is not above zero. |
| `src/pages/GetStarted.vue:114` | All tasks done hides Get Started | d | Moved to `complete_onboarding`. The page only asks the server. ad71c11b |
| `src/pages/GetStarted.vue:94` | A task's button marks the task done | a | Kept. Only the client knows that the user opened the setup page. The server computes the record tasks. |
| `src/pages/CommonForm/CommonForm.vue:543`, `SetupWizard.vue`, `ImportWizard.vue` | Required fields and import file checks | b | Kept. Frappe checks them on save and import. |
| `src/components/Report/filterToolbar.ts:79` | The fiscal year of a date preset | b | Kept. It copies `periods.get_fiscal_year` to fill a filter. The server runs the report for the dates it is sent. |
| `reports/AccountReport.ts:97`, `reports/Report.ts:154` | Report years start in 2000 | c | The server now refuses an earlier year. b32b72a7 |
| `reports/AccountReport.ts:122` | At least one period | b | Kept. The server refuses fewer. |
| `reports/BalanceSheet/BalanceSheet.ts:14`, `reports/GeneralLedger/GeneralLedger.ts:73` | Which filters the form offers | a | Kept. A filter that the form hides changes nothing that the server stores. |
| `reports/commonExporter.ts:69`, `:141` | The browser made the CSV and JSON files | c | Moved to `frappe_books.reports.export`, which checks Desk's export right. 58104324 |
| `reports/GoodsAndServiceTax/gstExporter.ts:36` | A GSTR export needs a GSTIN | c | Removed. The server checks it for both files. 58104324 |
| `reports/serverReport.ts:89` | Who can export a report | b | Kept to show the buttons. The server now checks it for every file. 58104324 |
| `src/components/Report/Mobile/MobileTree.ts:181` | The phone added up each item's rows and all rows | d | Each Stock Balance row carries its item's balance and the report's balance value. 16ba5c69 |
| `src/pages/Dashboard/Expenses.vue:68` | Total spending | a | Kept. It adds the rows that the chart shows, which are all the server's rows. |
| `src/utils/dashboard.ts:56` | The paid and unpaid list filters | b | Kept. They restate `dashboard.py`, and the list shows what the server returns. |

Rows per class: a 11, b 24, c 4, d 26. A row can cover more than one place.

All the rows have an outcome. No follow-up stays open.
