# Expected behavior

This file says how Frappe Books `version-16` must behave, so that a test, a fix or an audit can tell a bug from a choice.

## Which reference wins

1. ERPNext is the reference. Read its `develop` branch.
2. If ERPNext has no rule, use desktop Books (github.com/frappe/books).
3. If neither has a rule, decide, and write the decision in this file.

When Books differs from ERPNext and nobody decided that here, treat the difference as a bug.

## Where rules live

The server owns every business rule. The client shows what the server decides. A client check is allowed only as fast feedback for a server rule, with the same message.

When the user edits a form, the client sends the edited fields to the server preview. The server decides which values follow from the edit. `docs/server-rules.md` lists each rule the client held and what the server does with it.

## Numbers

- Rates per stock unit are stored to 9 decimals. A rate per stock unit can be less than the smallest currency unit, for example a gram of an item sold by the kilogram.
- Exchange rates are stored to 9 decimals.
- Amounts, totals, taxes and outstanding are stored to the currency precision.
- Round only a final value: a value that is stored or compared. Round it to the precision of its field.

## Invoices and quotes

- Pricing rules apply to sales quotes and sales invoices in the same way.
- An invoice made from a quote applies the pricing rules of its own date, as in ERPNext. A rule that no longer applies is removed, so the invoice total can differ from the quote.
- A "Discount Amount" pricing rule takes its amount off the row. The discount is at most the row amount. ERPNext takes the amount off each unit. Version-16 keeps its own rule by decision.
- An invoice row posts its amount net of its discount, as in ERPNext. Only a discount after tax posts on its own, to the discount account. An invoice submitted before this rule keeps its entries, and its cancel reverses them.
- When a draft changes to a party in another currency, the server gets the exchange rate again and prices the rows again. Rows with a manual rate and free rows keep their rate.
- A sales invoice made from a quote to a lead bills the lead's customer, at the quoted rates. If the customer bills in another currency than the quote, no invoice is made: the message names both currencies and asks for a new quotation in the customer's currency. Quoted fixed row discounts do not convert, and ERPNext also fails here.
- An invoice with a total of zero can be submitted. It posts no ledger entries and its status is Paid.
- An invoice with a submitted return cannot be cancelled. The message names the return to cancel first.

## Returns

- A return keeps the rates of its original invoice. A return row without a rate gets the rate it was sold at.
- Each return row links to its original row. A return row cannot take back more quantity than its original row has left, or at a higher rate.
- A return row with a fixed discount takes its share of the fixed discount of its original row.
- A return of serial numbered items takes the serial numbers that the original shipment or purchase receipt moved.
- An invoice return moves stock back to each shipment or purchase receipt that moved it.
- Returns of a sale that redeemed loyalty points give back its points by the share of the sale that they return, rounded down. The return that takes back the last item gives back the rest. A return gives back only the points that its own credit pays for, so it never leaves the customer owing. Returns with points cancel latest first, because each one counts the earlier ones. This is a Books decision, because ERPNext does not settle it.
- A credit or debit note keeps its own outstanding. It does not reduce the outstanding of its original invoice. This follows desktop Books, not ERPNext, which by default reduces the original's outstanding. The maintainer decided this.

## Payments and journal entries

- Payment amounts and journal entry amounts are rounded to the currency before they are checked or posted.
- The realised tax of an invoice adds up to its full tax when the invoice is fully paid, also after a payment is cancelled.
- While inventory is on, a journal entry can post to a stock account only when the account's balance already disagrees with the stock ledger's value at the posting date, to correct it. Books follows ERPNext here.
- One payment can settle an invoice together with a return of the same party, as in ERPNext. The return takes a negative allocation, and the allocations must add up to more than zero.

## Stock

- A stock movement row cannot move stock into the location it leaves.
- An invoice made from a shipment or purchase receipt bills only what is left after returns.
- A shipment or purchase receipt made from an invoice takes the rate of what the invoice posts for each row, net of the row's discount unless the discount comes after tax, in the company currency.
- A purchase receipt brings its stock in at its rows' rates net of their discounts.
- An invoice in another currency bills a shipment or purchase receipt at its value in the invoice currency.
- A stock ledger entry keeps the rate per unit that its stock moved at, to 9 decimals, and rounds only its value to the currency. Stock that leaves keeps the FIFO rate it left at. A transfer brings stock in at that rate, and a sales return takes it back at it.
- A purchase return takes stock at the cost its purchase receipt received it at. If no stock is left at that cost, it takes the oldest stock (first in, first out).
- Only a return takes quantities back. Another document refuses a negative quantity. A return makes its quantities negative.
- Stock cannot move through an expired batch. A material issue can take it, to write it off.
- A receipt of an item with a serial number series keeps its serial numbers in step with its quantity. It adds the missing ones from the series and drops the last ones past the quantity that the series made. It refuses other serial numbers past the quantity. ERPNext makes these serial numbers only on submit, so it has no rule for a draft.
- A material receipt can bring in stock at a rate of zero, for example free samples. ERPNext refuses it unless the row allows a zero valuation rate. Books has no such flag. The maintainer decided this.

## Point of Sale

- A shift closing has a row for every payment method that the shift opened with or took.
- An open shift that took payments cannot be cancelled. Close it.
- A refund cannot be more than the return owes.
- A POS sale is in the company currency. A customer who buys in another currency is billed outside the POS, as Books has no payments in the party currency.
- A new sale starts for the POS customer.
- A POS sale under a POS profile that does not allow discount changes takes the taxes that the templates give. Each time the sale is priced, each row takes its item's tax template as it is then, so a held sale follows a template changed since. A tax template that the client or an API caller sends on a row is replaced. Other invoices keep their own row taxes. ERPNext has no such rule, because its POS cashier cannot edit taxes.

## Masters and settings

- A tax cannot list one account twice.
- The expense account of a loyalty program is an expense ledger.
- The lowest tier of a loyalty program starts at a spend of 0.
- A sale earns at the tier of the customer's total spend in its loyalty program: the submitted sales and returns of the program up to the sale's date, plus the sale. ERPNext adds up its point entries instead. Books adds up the invoices, so a sale that earned no points also counts, and a sale that has several point entries counts once.
- The maximum use of a loyalty program counts redemptions. At the limit, the program refuses more redemptions but stays enabled and keeps earning points. ERPNext has no use limit; this is a Books decision.
- The conversion factor of an item's own stock unit is 1.
- A price list is for selling, buying or both.
- A number series prefix cannot contain `.`, `#`, `{` or `}`. The prefix and its digits fit in 140 characters.
- An item price cannot be negative.
- A new pricing rule starts as a price discount.
- The company currency and country cannot change, or be set from blank, while the ledger has an entry that is not reverted, as in ERPNext.
- A custom field takes its fieldname from its label, as desktop Books makes it. When the label gives a name no database column can take, for example in Devanagari or a long Japanese label, the field gets a generated fieldname. Desktop Books takes such a name, because SQLite allows it.
- Deleting a lead's customer puts the lead at Interested, as in ERPNext. While a submitted quote to the lead remains, the lead goes to Quotation instead.

## Reports

- A link to a report opens it with only the filters of the link. Back keeps the filters that the user set.
- A General Ledger grouped by reference has no opening balance in its Closing row.
- Income and expense accounts open at the start of the fiscal year of the From Date, as in ERPNext. Books has no period closing, so a Trial Balance shows the income and expense of earlier years as one "Profit / Loss of Earlier Years" row, and its openings balance. A General Ledger not filtered or grouped by account or party opens with every year, as its opening is the balance of the whole ledger.
- A dated report (Trial Balance, General Ledger, Stock Balance, Stock Ledger) needs a From Date on or before its To Date.
- Report years start in 2000. This limit is a Books decision, because ERPNext has none. It stops a report from building thousands of period columns.
- A report shows at most 400 periods, a little over 33 years of months. This limit is a Books decision, because ERPNext has none. It stops a report from running a ledger query for each of thousands of periods.

## India GST

- A GSTIN must have a valid check digit. State code 97 (Other Territory) is valid.
- An HSN or SAC code has 4, 6 or 8 digits.
- A sale with CGST and SGST to a party without a state is an in-state sale in the company state.
- A sale to an address outside India goes to the Exports section of GSTR-1.
- A purchase from an unregistered supplier goes to the B2BUR section of GSTR-2.
- A sales return prints as a credit note and a purchase return as a debit note. Each names its original invoice.

## Missing features

ERPNext has these features and Books does not. Each one is new work, so it needs the maintainer's decision before it starts:

- An Amend action for a cancelled document.
- A discount on the whole invoice.
- Payments in the party currency, with exchange gain or loss.
- Allocation of a submitted advance payment to an invoice later.

## Books-only features

A row discount after tax is a Books feature. ERPNext has no such discount.
