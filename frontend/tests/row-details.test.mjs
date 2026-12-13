import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  fyo,
  getRowDetails,
  getRowSummary,
  newFrappeDoc,
} from './helpers/frappe.mjs';
import { loadFrappeModels } from './helpers/models.mjs';

await loadFrappeModels();

test('row details list every visible column of a row', () => {
  fyo.singles.AccountingSettings = { enable_discounting: true };
  const invoice = newFrappeDoc('SalesInvoice', {
    items: [
      {
        item: 'Widget',
        quantity: 2,
        transfer_quantity: 2,
        rate: fyo.pesa(50),
        amount: fyo.pesa(100),
      },
    ],
  });
  const details = getRowDetails(invoice.items[0]);
  const byKey = Object.fromEntries(
    details.map((detail) => [detail.key, detail])
  );

  for (const key of ['name', 'idx', 'parent', 'parentfield']) {
    assert.equal(byKey[key], undefined);
  }
  assert.equal(byKey.description.value, '—');
  assert.equal(byKey.set_item_discount_amount.value, 'No');
  assert.deepEqual(
    details.filter((detail) => detail.emphasis).map((detail) => detail.key),
    ['amount']
  );
});

test('a row summary pairs the quantity with the rate in its unit', () => {
  const invoice = newFrappeDoc('SalesInvoice', {
    items: [
      {
        item: 'Paper',
        qty: 6,
        transfer_quantity: 6,
        transfer_unit: 'Box',
        quantity: 300,
        unit_conversion_factor: 50,
        rate: fyo.pesa(62),
        transfer_rate: fyo.pesa(3100),
        amount: fyo.pesa(18600),
      },
    ],
  });
  const row = invoice.items[0];
  const fields = row.schema.tableFields.map((name) => row.fieldMap[name]);

  assert.equal(getRowSummary(row, fields).meta, '6 × 3,100.00');
});

test('a tax row summary shows its rate only when its items share one', () => {
  const invoice = newFrappeDoc('SalesInvoice', {
    taxes: [
      { account: 'CGST', rate: 9, amount: fyo.pesa(27) },
      { account: 'SGST', rate: 0, amount: fyo.pesa(43.67) },
    ],
  });
  const summaries = invoice.taxes.map((row) =>
    getRowSummary(
      row,
      ['account', 'rate', 'amount'].map((name) => row.fieldMap[name])
    )
  );

  assert.deepEqual(
    summaries.map(({ title, meta }) => [title, meta]),
    [
      ['CGST', '9%'],
      ['SGST', ''],
    ]
  );
});

test('a journal row summary shows the side that has the amount', () => {
  const entry = newFrappeDoc('JournalEntry', {
    accounts: [
      { account: 'Cash', debit: fyo.pesa(5000), credit: fyo.pesa(0) },
      { account: 'Payable', debit: fyo.pesa(0), credit: fyo.pesa(5000) },
    ],
  });
  const summaries = entry.accounts.map((row) => {
    const fields = row.schema.tableFields.map((name) => row.fieldMap[name]);
    const summary = getRowSummary(row, fields);
    return [summary.title, summary.meta, summary.amount, summary.amountLabel];
  });

  assert.deepEqual(summaries, [
    ['Cash', '', '5,000.00', 'Debit'],
    ['Payable', '', '5,000.00', 'Credit'],
  ]);
  const debit = getRowDetails(entry.accounts[0]).find((d) => d.emphasis);
  assert.equal(debit.key, 'debit');
});

test('a stock movement row summary closes on its amount, and its sheet stresses that amount', () => {
  const movement = newFrappeDoc('StockMovement', {
    items: [
      {
        item: 'Paper',
        from_location: 'Stores',
        quantity: 2,
        rate: fyo.pesa(300),
        amount: fyo.pesa(600),
      },
    ],
  });
  const [row] = movement.items;
  const fields = row.schema.tableFields.map((name) => row.fieldMap[name]);

  const summary = getRowSummary(row, fields);
  assert.deepEqual(
    [summary.title, summary.meta, summary.amount],
    ['Paper', '2 × 300.00 · Stores', '600.00']
  );
  const amount = getRowDetails(row).find((d) => d.emphasis);
  assert.equal(amount.key, 'amount');
});
