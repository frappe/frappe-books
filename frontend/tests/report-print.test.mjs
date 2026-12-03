import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  GeneralLedger,
  getCellTypeStyle,
  getPrintedFilters,
  makeFyo,
} from './helpers/accounting.mjs';
import { ReportPrintView } from './helpers/ui.mjs';

test('a printed report states the filters it ran with', async () => {
  const report = new GeneralLedger(await makeFyo());
  report.filters = report.getFilters();
  report.referenceType = 'All';
  report.groupBy = 'none';
  report.party = 'Acme Retail';
  report.reverted = true;

  assert.equal(
    getPrintedFilters(report),
    'Party: Acme Retail · Include Cancelled'
  );
});

test('printed cells keep the indent, bold and italics of the report', () => {
  const row = { cells: [], isGroup: true };

  assert.deepEqual(getCellTypeStyle({ indent: 2, italics: true }, row), {
    fontWeight: 'bold',
    fontStyle: 'italic',
    paddingInlineStart: '2.5rem',
  });
});

test('the print view takes every row and column of a reloaded report', () => {
  const view = { start: 3, limit: 7, columnSelection: [true, false] };
  const watch = ReportPrintView.watch;

  watch['report.reportData'].call(view, new Array(92).fill({}));
  watch['report.columns'].call(view, new Array(4).fill({}));

  assert.deepEqual(view, {
    start: 1,
    limit: 92,
    columnSelection: [true, true, true, true],
  });
});
