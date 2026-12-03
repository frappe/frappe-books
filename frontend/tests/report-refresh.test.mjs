import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  appFyo,
  GeneralLedger,
  getReportDefaultFilters,
  makeFyo,
  reactive,
  showReport,
  watchSyncEffect,
} from './helpers/accounting.mjs';
import { reportResult, stubServer } from './helpers/server.mjs';
import { ReportPage } from './helpers/ui.mjs';

test('a report shown again refetches its data', async () => {
  const calls = [];
  const report = {
    setFilters: async () => {},
    setReportData: async (...args) => calls.push(args),
  };
  appFyo.store.reports.GeneralLedger = report;

  assert.equal(await showReport('GeneralLedger'), report);
  assert.deepEqual(calls, [[undefined, true]]);
  delete appFyo.store.reports.GeneralLedger;
});

test('a report opened with filters runs once on the server', async () => {
  const calls = stubServer((method) =>
    method.endsWith('get_default_filters')
      ? { from_date: '2025-01-01', to_date: '2025-12-31' }
      : reportResult([['account', 'Data']], [])
  );
  const runs = () =>
    calls.filter((c) => c.method === 'frappe.desk.query_report.run');
  const filters = {
    voucherType: 'Books Payment Entry',
    partyType: 'Books Customer',
    party: 'Acme',
  };

  const report = await showReport('GeneralLedger', filters);
  assert.equal(runs().length, 1);
  assert.equal(runs()[0].args.filters.party_type, 'Books Customer');
  assert.equal(runs()[0].args.filters.party, 'Acme');
  assert.equal(runs()[0].args.filters.voucher_type, 'Books Payment Entry');

  assert.equal(await showReport('GeneralLedger', { party: 'Beta' }), report);
  assert.equal(runs().length, 2);
  assert.equal(runs()[1].args.filters.party, 'Beta');
  delete appFyo.store.reports.GeneralLedger;
});

test('a report shown again with new filters updates the page', async () => {
  stubServer((method) =>
    method.endsWith('get_default_filters')
      ? { from_date: '2025-01-01', to_date: '2025-12-31' }
      : reportResult([['account', 'Data']], [])
  );
  const page = reactive(await showReport('GeneralLedger', { party: 'Acme' }));
  const shown = [];
  watchSyncEffect(() => shown.push(page.get('party')));

  await showReport('GeneralLedger', { party: 'Beta' });
  assert.equal(shown.at(-1), 'Beta');
  delete appFyo.store.reports.GeneralLedger;
});

test('phone filter defaults reuse the fetched server defaults', async () => {
  const calls = stubServer((method) =>
    method.endsWith('get_default_filters')
      ? { from_date: '2025-01-01', to_date: '2025-12-31' }
      : reportResult([['account', 'Data']], [])
  );
  const report = await showReport('GeneralLedger', { party: 'Acme' });

  const defaults = await getReportDefaultFilters(report);
  assert.equal(defaults.party, null);
  assert.equal(defaults.toDate, '2025-12-31');
  const defaultCalls = calls.filter((c) =>
    c.method.endsWith('get_default_filters')
  );
  assert.equal(defaultCalls.length, 1);
  delete appFyo.store.reports.GeneralLedger;
});

test('a link opens a report with only its own filters', async () => {
  const calls = stubServer((method) =>
    method.endsWith('get_default_filters')
      ? { from_date: '2025-01-01', to_date: '2025-12-31' }
      : reportResult([['account', 'Data']], [])
  );
  const runs = () =>
    calls.filter((c) => c.method === 'frappe.desk.query_report.run');
  await showReport('GeneralLedger', {
    partyType: 'Books Customer',
    party: 'Acme',
  });

  await showReport('GeneralLedger', {
    voucherType: 'Books Payment Entry',
    voucherNo: 'PAY-1',
    fromDate: '2025-03-04',
    toDate: '2025-03-04',
  });
  const documentFilters = runs().at(-1).args.filters;
  assert.equal(documentFilters.party_type, 'All');
  assert.equal(documentFilters.party, undefined);
  assert.equal(documentFilters.voucher_no, 'PAY-1');

  await showReport('GeneralLedger', {});
  const defaultFilters = runs().at(-1).args.filters;
  assert.equal(defaultFilters.voucher_type, 'All');
  assert.equal(defaultFilters.voucher_no, undefined);
  assert.equal(defaultFilters.from_date, '2025-01-01');
  delete appFyo.store.reports.GeneralLedger;
});

test('a report shown again without a link keeps the filters the user set', async () => {
  const calls = stubServer((method) =>
    method.endsWith('get_default_filters')
      ? { from_date: '2025-01-01', to_date: '2025-12-31' }
      : reportResult([['account', 'Data']], [])
  );
  const report = await showReport('GeneralLedger', {});
  await report.setFilters({
    voucherType: 'Books Payment Entry',
    voucherNo: 'PAY-1',
    fromDate: '2025-03-04',
  });

  await showReport('GeneralLedger');

  const run = calls.filter((c) => c.method === 'frappe.desk.query_report.run');
  assert.equal(run.at(-1).args.filters.voucher_no, 'PAY-1');
  assert.equal(run.at(-1).args.filters.from_date, '2025-03-04');
  delete appFyo.store.reports.GeneralLedger;
});

test('the report page takes the filters of a route only when the route is new', () => {
  const page = { appliedQuery: null };
  for (const name of ['getNewRouteFilters', 'getRouteFilters']) {
    page[name] = ReportPage.methods[name].bind(page);
  }
  const link = { defaultFilters: JSON.stringify({ party: 'Acme' }) };

  page.$route = { query: link };
  assert.deepEqual(page.getNewRouteFilters(), { party: 'Acme' });
  // Back to the same route.
  page.$route = { query: { ...link } };
  assert.equal(page.getNewRouteFilters(), undefined);
  page.$route = { query: {} };
  assert.deepEqual(page.getNewRouteFilters(), {});
});

test('a report run that answers after a newer one leaves its data', async () => {
  const answers = {};
  stubServer(
    (_method, args) =>
      new Promise((resolve) => {
        answers[args.filters.from_date] = () =>
          resolve(reportResult([['account', 'Data']], [{ account: 'Cash' }]));
      })
  );
  const report = new GeneralLedger(await makeFyo());
  report.filters = report.getFilters();

  report.fromDate = '2025-01-01';
  const older = report.setReportData();
  report.fromDate = '2025-11-01';
  const newer = report.setReportData();
  while (Object.keys(answers).length < 2) {
    await new Promise((resolve) => setImmediate(resolve));
  }
  answers['2025-11-01']();
  await newer;
  const rows = report.reportData;
  answers['2025-01-01']();
  await older;

  assert.equal(report.reportData, rows);
  assert.equal(report.loading, false);
});
