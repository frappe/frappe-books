# Business rules on the server

The server owns every business rule of /books. The client shows what the server decides. A client check is only fast feedback, and the server must enforce the same rule with the same message.

This audit covers `frontend/models`, `frontend/src/utils`, `frontend/src/components`, `frontend/src/pages` and `frontend/reports` on version-16. A line number points to the code as it is now. For code that a change removed, it points to the code before this work (`fc522f71`). The Outcome column names the commit on this branch.

## Classes

- **a**: display only, for example formatting, layout or which button shows. Nothing that the server stores depends on it.
- **b**: a fast client check or value that mirrors a server rule. The server enforces the same rule.
- **c**: a rule that only the client enforces.
- **d**: the client computes a value that the server stores, or decides what the server must do.

## How the client tells the server about an edit

A preview sends `changed`: the fields that the user edited since the server last answered a preview (`src/frappe/document.ts:1122`). A row field goes as `table.row.field`. The server decides what follows from each edit (`frappe_books/preview.py`). Frappe's `/api/v2` `run_doc_method` gives `changed` only to a preview method that takes it.

The client keeps one generic fact: a value that it sent empty and that the server filled stays the server's until the user edits it (`src/frappe/document.ts:1173`). Later previews send that value empty, so the server fills it again. The client does not know which fields these are. The server decides it with each answer.

## Audit

| Client file:line | Rule | Class | Outcome |
| --- | --- | --- | --- |
| `src/frappe/document.ts:99`, `:999` | Each model lists the fields that an edit fills again (`refills`) | d | Removed. Each preview sends `changed`. 91898501, 90a17f24 |
| `models/invoices/Invoice.ts:55`, `:219` | A new party clears the party account, currency and exchange rate. A new date fetches the exchange rate again. | d | Moved to `follow_edits` in the invoice preview (`accounting/invoice.py:156`). 3e16797b |
| `models/invoices/Invoice.ts:229` (`repriceRows`) | A new party, date, price list, currency or exchange rate prices rows again, except manual rows and returns | d | Moved to the invoice preview. 3e16797b |
| `models/invoices/Invoice.ts:39` | Payment and stock follow-ups have no client default | b | Kept. The list only says that these checks have no client default. The server decides their value. |
| `models/invoices/Invoice.ts:183` | A foreign currency needs an exchange rate | b | Kept. The server refuses a missing rate with "Set an exchange rate from X to Y above zero". The field shows "is required". |
| `models/invoices/InvoiceItem.ts:101`, `:146` | An edited item, unit, rate or quantity lets the server fill the fields that follow | d | Moved to `ROW_FOLLOWS` in the invoice preview (`accounting/invoice.py:51`). c798fabb |
| `models/invoices/InvoiceItem.ts:161` | A typed rate sets `is_manual_rate`. A new item or unit clears it. A new purchase item clears the batch. | d | Moved to `follow_row_edits` (`accounting/invoice.py:176`). c798fabb |
| `models/invoices/InvoiceItem.ts:169` | A return row takes a negative quantity | d | Removed. The server signs it in `set_quantity_signs`. The cart skips its stock check for a return. c798fabb |
| `models/inventory/units.ts:44`, `models/invoices/InvoiceItem.ts:206` | Transfer unit and batch quantity | b | Kept. The messages match `units.py` and `availability.py`. |
| `models/invoices/SalesInvoice.ts:111` | Ask before an automatic stock transfer of short stock | a | Kept. It only asks. The server refuses short stock on submit. |
| `models/inventory/stockRows.ts:7`, `StockMovementItem.ts:29`, `StockTransferItem.ts:45` | Stock row refills | d | Moved to the stock movement, shipment and receipt previews (`inventory/transaction.py:99`, `:177`). 9c536251 |
| `models/inventory/StockTransfer.ts:74` | A picked invoice fills the party, return and rows | b | Kept. The values come from the server's mapper. The client only asks for them when the user picks the invoice, as ERPNext's Get Items From does. |
| `models/baseModels/Payment/Payment.ts:69` | A new party, type or method lets the server fill accounts and type | d | Moved to the payment preview (`accounting/payment.py:43`). cf1053ec |
| `models/baseModels/PaymentFor/PaymentFor.ts:20` | A new invoice lets the server fill its amount | d | Moved to the payment preview. cf1053ec |
| `models/baseModels/JournalEntry/JournalEntry.ts:44` | An empty row takes the amount that balances the entry | d | Moved to `fill_balancing_amount` in the journal entry preview. 1c64bd86 |
| `models/baseModels/CouponCode/CouponCode.ts:23` | A coupon code made from its name | d | Moved to the coupon preview, which names a new coupon by its code. 642cc0c3 |
| `models/baseModels/PriceList/PriceListItem.ts:10`, `PricingRuleItem/PricingRuleItem.ts:10` | A new item gives its unit | d | Moved to the price list and pricing rule previews. 3c7c5c10 |
| `models/baseModels/Party/Party.ts:43` | A new role gives its default account | d | Moved to a new party preview, which `before_validate` shares. 1b8139de |
| `models/baseModels/PricingRule/PricingRule.ts:46` | Minimum below maximum, from date before to date | b | Kept. The messages match `books_pricing_rule.py`. |
| `models/baseModels/LoyaltyProgram/LoyaltyProgram.ts:33` | A check on the read-only used count, with a rule that the server did not have | c | The check is now on the maximum use, as the server checks it. 2e9863f7 |
| `models/baseModels/Item/Item.ts:56` | No negative rate, with its own message | b | Removed. Every non-negative field now shows Frappe's message (`src/frappe/document.ts:692`). 313b117f |
| `models/baseModels/Item/Item.ts:52` | A barcode has 12 digits, with another message than the server's | b | The message now matches `books_item.py`. efcab42c |
| `src/frappe/validation.ts:23`, `models/baseModels/AccountingSettings/AccountingSettings.ts:77`, `SetupWizard.ts:18` | Email and phone | b | Kept. Frappe checks them on save. |
| `models/baseModels/SystemSettings/SystemSettings.ts:62` | Display precision from 0 to 9 | b | Kept. The message matches. |
| `models/baseModels/CustomForm/CustomField.ts:43` | A fieldname that exists | b | Kept. The server checks it. |
| `models/baseModels/Account/Account.ts:40`, `src/pages/ChartOfAccounts.vue:384` | A root account or a group with children cannot be deleted | b | Kept. The messages match `books_account.py`. |
| `src/pages/ChartOfAccounts.vue:522` | A new child account takes the parent's root type and account type | d | Removed. The server sets both from the parent. 05bdad5c |
| `models/inventory/posStock.ts:73`, `src/utils/pos.ts:76` | POS stock and quantity checks | b | Kept. The server gives the shortfalls and refuses them on submit. |
| `src/utils/posCart.ts:98` | A cart quantity is above zero | b | Kept. The server refuses zero with "Item quantity cannot be zero", and a negative quantity outside a return with the same message as the cart. |
| `src/utils/posCart.ts:296` | The other quantity shows at once | b | Kept for the instant stock check. The edit goes in `changed`, and the server works the other quantity out again. |
| `src/utils/posCart.ts:155` | A discount amount sets `set_item_discount_amount`, and a percent clears it | d | Moved to `ROW_FOLLOWS`, as ERPNext keeps one of the two. c798fabb |
| `src/utils/posCart.ts:159` | Rate and discount limits | b | Kept. The messages match `invoice.py`. |
| `src/utils/posCart.ts:110`, `:139`, `:323` | A changed quantity or unit lets the server pick serial numbers again | d | Moved to the sales invoice preview. c798fabb |
| `src/utils/posCart.ts:263`, `:308` | Serial number count, batch required | b | Kept. The messages match `stock.py`. |
| `src/utils/posCheckout.ts:108`, `:208` | Tenders are complete. A refund pays at most what is due. | b | Kept. The server checks them on submit. |
| `src/utils/posDiscounts.ts:55` | Points available, redemption within the total. The dialog's points set the redeem check. | b | Kept. The messages match `loyalty.py`, which refuses a redeem check without points. |
| `src/utils/posSetup.ts:66` | Warn of missing POS settings | a | Kept. It only warns. The server refuses a missing account where it uses it. |
| `src/utils/pos.ts:299` | Cart subtotal, discount and loyalty amount | a | Kept. They are the server's `net_total`, `total_discount` and `loyalty_points_amount`. Develop's 2fe78d0b does not apply. |
| `src/utils/pos.ts:279` | The tax line of the cart | a | Kept. It adds the server's tax rows for the label. |
| `src/components/StatusPill.vue:56` | The paid amount of a Partly Paid invoice | a | Kept. It subtracts stored server values for the label. The server stores the status. |
| `src/pages/POS/KeyboardModal.vue:82` | No negative value, percent up to 100, with messages of its own | b | Removed. The cart check gives the server's messages. ef86656a |
| `src/pages/POS/ClosePOSShiftModal.vue:250` | The closing count starts from the opening count | d | Moved to `set_closing_cash` in the closing shift preview. ae184e5c |
| `src/utils/posShift.ts:60` | A new shift lists every payment method and takes the POS Settings profile | d | Moved to the opening shift preview. The client keeps the zero count of each denomination, as on develop. ee9894e4 |
| `models/inventory/Point of Sale/POSOpeningShift.ts:45` | The counted opening cash | a | Kept. It adds the counted rows for the label. The server sets the cash amount and refuses a different one. |
| `src/pages/POS/POS.vue:748` | A new sale keeps the last sale's customer | d | Each new sale starts for the server's POS customer, as in ERPNext. f8375454 |
| `src/pages/POS/POS.vue:791` | No new items on a return | a | Kept. The POS offers no item picker for a return. |
| `src/pages/POS/POS.vue:436` | Pay needs items and a customer | b | Kept. The server requires both. |
| `src/pages/POS/SavedInvoiceModal.vue:77` | Which sales the POS lists as saved or settled | a | Kept. It only filters the list. |
| `src/pages/POS/LoyaltyProgramModal.vue:113` | No negative points | b | Kept. The message matches. |
| `src/components/POS/CashCountTable.vue:30`, `src/pages/POS/MobileCashCount.vue:51` | The count stepper stops at zero | a | Kept. It is the control's floor. The server refuses a negative count. |
| `src/pages/POS/ItemEnquiryModal.vue:50` | An enquiry's contact starts as the customer's phone number | d | Moved to the item enquiry's save and preview. e947f713 |
| `src/components/Controls/ExchangeRate.vue:136` | The rate from two amounts | a | Kept. It converts the input. The server refuses a rate that is not above zero. |
| `src/pages/GetStarted.vue:75` | All tasks done hides Get Started | d | Moved to `complete_onboarding`. The page only asks the server. 209ac76f |
| `src/pages/GetStarted.vue:94` | A task's button marks the task done | a | Kept. Only the client knows that the user opened the setup page. The server computes the record tasks. |
| `src/pages/CommonForm/CommonForm.vue:510`, `SetupWizard.vue`, `ImportWizard.vue` | Required fields and import file checks | b | Kept. Frappe checks them on save and import. |
| `src/components/Report/filterToolbar.ts:78` | The fiscal year of a date preset | b | Kept. It copies `periods.get_fiscal_year` to fill a filter. The server runs the report for the dates it is sent. |
| `reports/AccountReport.ts:97`, `reports/Report.ts:154` | Report years start in 2000 | c | The server now refuses an earlier year. 876d772d |
| `reports/AccountReport.ts:122` | At least one period | b | Kept. The server refuses fewer. |
| `reports/commonExporter.ts:69`, `:141` | The browser made the CSV and JSON files | c | Moved to `frappe_books.reports.export`, which checks Desk's export right. 0f290483 |
| `reports/GoodsAndServiceTax/gstExporter.ts:36` | A GSTR export needs a GSTIN | c | Removed. The server checks it for both files. 0f290483 |
| `reports/serverReport.ts:86` | Who can export a report | b | Kept to show the buttons. The server now checks it for every file. 0f290483 |
| `src/components/Report/Mobile/MobileTree.ts:172` | The phone added up each item's rows and all rows | d | Each Stock Balance row carries its item's balance and the report's balance value. d009ba93 |
| `src/pages/Dashboard/Expenses.vue:68` | Total spending | a | Kept. It adds the rows that the chart shows, which are all the server's rows. |
| `src/utils/dashboard.ts:56` | The paid and unpaid list filters | b | Kept. They restate `dashboard.py`, and the list shows what the server returns. |

## Not on version-16

- Develop's tax template and tax row follow-ups (fbbf5088, d47a3008): version-16 has no tax template rows or charge types on an invoice. The server computes the tax rows.
- Develop's write-off signing (77203491, in part): version-16 keeps the write-off a positive amount and the client does not sign it.

All the rows have an outcome. No follow-up stays open.
