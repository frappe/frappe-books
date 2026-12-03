import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  getDashboardData,
  getInvoiceListFilters,
  getInvoiceSummary,
} from './helpers/accounting.mjs';
import { stubServer } from './helpers/server.mjs';
import { BaseDashboardChart } from './helpers/ui.mjs';

test('dashboard figures come from the server for the chosen period', async () => {
  const calls = stubServer(() => ({ months: [], has_data: false }));

  await getDashboardData('get_cashflow', 'This month');
  await getInvoiceSummary('Books Sales Invoice', 'YTD');

  assert.deepEqual(calls, [
    {
      method: 'frappe_books.reports.dashboard.get_cashflow',
      args: { period: 'This month' },
    },
    {
      method: 'frappe_books.reports.dashboard.get_invoice_summary',
      args: { doctype: 'Books Sales Invoice', period: 'YTD' },
    },
  ]);
});

test('paid and unpaid lists show the submitted invoices of the period', () => {
  const summary = { from_date: '2031-09-01', before_date: '2031-10-01' };
  const filters = (operator) => [
    ['docstatus', '=', 1],
    ['outstanding_amount', operator, 0],
    ['posting_date', '>=', '2031-09-01'],
    ['posting_date', '<', '2031-10-01'],
  ];

  assert.deepEqual(getInvoiceListFilters(summary, true), filters('='));
  assert.deepEqual(getInvoiceListFilters(summary, false), filters('!='));
});

test('a dashboard chart shows the period chosen last when an earlier one answers last', async () => {
  const answers = [];
  const shown = [];
  const chart = { ...BaseDashboardChart.data(), period: 'This Quarter' };
  Object.assign(chart, {
    loadData: BaseDashboardChart.methods.loadData.bind(chart),
    fetchData: () => new Promise((resolve) => answers.push(resolve)),
    setData: (data) => shown.push(data),
  });

  const quarter = chart.loadData();
  chart.period = 'This Month';
  const month = chart.loadData();
  answers[1]('month');
  await month;
  answers[0]('quarter');
  await quarter;

  assert.deepEqual(shown, ['month']);
  assert.equal(chart.isLoaded, true);
});
