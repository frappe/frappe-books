import assert from 'node:assert/strict';
import { test } from 'node:test';
import { getReportCellColorClass } from './helpers/accounting.mjs';
import { fyo, StockBalance } from './helpers/frappe.mjs';

test('report cells round with the system display precision', () => {
  assert.equal(
    getReportCellColorClass({ rawValue: 0.004 }, 3),
    'text-ink-gray-7'
  );
  assert.equal(
    getReportCellColorClass({ rawValue: 0.0004 }, 3),
    'text-ink-gray-5'
  );
});

test('a rate column shows the decimals the server gives it', () => {
  const report = new StockBalance(fyo);
  report.columns = [
    { fieldname: 'valuation_rate', fieldtype: 'Currency', precision: 9 },
    { fieldname: 'balance_value', fieldtype: 'Currency' },
  ];
  const values = (row) =>
    report.getReportRow(row).cells.map(({ value }) => value);

  assert.deepEqual(
    values({ valuation_rate: 0.012345679, balance_value: 30.86 }),
    ['0.012345679', '30.86']
  );
  assert.deepEqual(values({ valuation_rate: 10, balance_value: 0.004 }), [
    '10.00',
    '0.00',
  ]);
});
