import assert from 'node:assert/strict';
import { after, test } from 'node:test';
import {
  GSTR1,
  GeneralLedger,
  getServerExport,
  makeFyo,
} from './helpers/accounting.mjs';

after(() => {
  delete globalThis.window;
});

function bootWithExport(canExport) {
  globalThis.window = {
    frappe: {
      boot: {
        allowed_reports: {
          'Books General Ledger': { ref_doctype: 'Books Ledger Entry' },
          'Books GSTR-1': { ref_doctype: 'Books Sales Invoice' },
        },
        user: { can_export: canExport },
      },
    },
  };
}

test('reports offer CSV and JSON only when their doctype can be exported', async () => {
  const fyo = await makeFyo();
  const labels = (report) => report.getActions().map((action) => action.label);

  bootWithExport(['Books Ledger Entry']);
  assert.deepEqual(labels(new GeneralLedger(fyo)), ['CSV', 'JSON']);
  assert.deepEqual(labels(new GSTR1(fyo)), []);

  bootWithExport(['Books Sales Invoice']);
  assert.deepEqual(labels(new GeneralLedger(fyo)), []);
  assert.deepEqual(labels(new GSTR1(fyo)), ['CSV', 'JSON']);
});

test("an export is the file the server makes for the report's filters", async () => {
  const fyo = await makeFyo();
  const report = new GeneralLedger(fyo);
  report.filters = [{ fieldname: 'referenceType', fieldtype: 'Select' }];
  report.referenceType = 'Books Sales Invoice';
  globalThis.window = { location: { hostname: 'books.localhost' } };
  const requests = [];
  globalThis.fetch = async (url, options) => {
    requests.push({ url, body: JSON.parse(options.body) });
    return Response.json({ message: 'reference_type\r\nSalesInvoice' });
  };

  const data = await getServerExport('csv', report);

  assert.equal(data, 'reference_type\r\nSalesInvoice');
  assert.deepEqual(requests, [
    {
      url: '/api/method/frappe_books.reports.export.export_report',
      body: {
        report_name: 'Books General Ledger',
        filters: { reference_type: 'Books Sales Invoice' },
        file_format: 'csv',
        title: report.reportName,
      },
    },
  ]);
});
