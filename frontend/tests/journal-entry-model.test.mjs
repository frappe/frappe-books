import assert from 'node:assert/strict';
import { test } from 'node:test';
import { getFilterFields } from './helpers/accounting.mjs';
import {
  frappeModels,
  fyo,
  getModel,
  getSchema,
  newFrappeDoc,
  stubFrappe,
} from './helpers/frappe.mjs';
import { getLayout, loadFrappeModels } from './helpers/models.mjs';
import { previousForms } from './helpers/previousForms.mjs';

await loadFrappeModels();
const { JournalEntry } = frappeModels;

for (const schemaName of ['JournalEntry', 'JournalEntryAccount']) {
  test(`the ${schemaName} form shows the fields, labels, placeholders and sections it showed`, () => {
    const schema = getSchema(schemaName);
    assert.deepEqual(getLayout(schema), previousForms.layouts[schemaName]);
    assert.equal(schema.label, previousForms.labels[schemaName]);
  });
}

test('journal entry rows show the columns they showed', () => {
  assert.deepEqual(
    getSchema('JournalEntryAccount').tableFields,
    previousForms.tableFields.JournalEntryAccount
  );
});

test('a new journal entry is numbered as before, and its accounts group by root type', () => {
  const entry = newFrappeDoc('JournalEntry');
  assert.match(entry.name, /^New Journal Entry \d{2}$/);
  assert.equal(entry.isTransactional, true);
  const [account] = getSchema('JournalEntryAccount').fields;
  assert.deepEqual([account.groupBy, account.create], ['root_type', false]);
  assert.equal(getSchema('JournalEntry').fields[1].create, true);
});

test('a new journal entry is saved without its temporary name, which the server replaces', async () => {
  const requests = stubFrappe(({ path, body }) =>
    path.endsWith('run_doc_method')
      ? { docs: [body.document] }
      : { data: { ...body, name: 'JV-1001', modified: '2026-09-30 10:00:00' } }
  );
  const entry = newFrappeDoc('JournalEntry', {
    naming_series: 'JV-',
    voucher_type: 'Journal Entry',
    accounts: [
      { account: 'Cash', debit_in_account_currency: fyo.pesa(5) },
      { account: 'Capital', credit_in_account_currency: fyo.pesa(5) },
    ],
  });
  await entry.sync();

  const insert = requests.find(
    ({ method, path }) => method === 'POST' && path.endsWith('Entry')
  );
  assert.equal('name' in insert.body, false);
  assert.equal(entry.name, 'JV-1001');
});

test('references hide on a submitted entry without them', () => {
  const entry = newFrappeDoc('JournalEntry', { cheque_no: 'CHQ-1' });
  const hidden = (fieldname) =>
    entry.getFieldState(entry.fieldMap[fieldname]).hidden;
  assert.equal(hidden('user_remark'), false);

  entry.docstatus = 1;
  assert.equal(hidden('user_remark'), true);
  assert.equal(hidden('cheque_no'), false);
});

/** Answers previews as the server: the first row without amounts takes what balances the entry. */
function stubBalancingServer() {
  const amount = (row, field) => Number(row[field] ?? 0);
  stubFrappe(({ body }) => {
    const rows = body.document.accounts.map((row) => ({ ...row }));
    const difference = rows.reduce(
      (total, row) =>
        total +
        amount(row, 'debit_in_account_currency') -
        amount(row, 'credit_in_account_currency'),
      0
    );
    const row = rows.find(
      (row) =>
        !amount(row, 'debit_in_account_currency') &&
        !amount(row, 'credit_in_account_currency')
    );
    if (row && difference) {
      const field =
        difference > 0
          ? 'credit_in_account_currency'
          : 'debit_in_account_currency';
      row[field] = Math.abs(difference);
    }
    return { docs: [{ ...body.document, accounts: rows }] };
  });
}

test('the server balances the entry on a row without amounts until the user types one', async () => {
  stubBalancingServer();
  const entry = newFrappeDoc('JournalEntry');
  await entry.append('accounts', { account: 'Cash' });
  await entry.accounts[0].set('debit_in_account_currency', fyo.pesa(100));
  await entry.append('accounts', { account: 'Capital' });
  await entry.whenFilled();
  assert.equal(entry.accounts[1].credit_in_account_currency.float, 100);

  await entry.accounts[0].set('debit_in_account_currency', fyo.pesa(150));
  await entry.whenFilled();
  assert.equal(entry.accounts[1].credit_in_account_currency.float, 150);

  await entry.accounts[1].set('credit_in_account_currency', fyo.pesa(120));
  await entry.append('accounts', { account: 'Bank' });
  await entry.whenFilled();
  assert.equal(entry.accounts[1].credit_in_account_currency.float, 120);
  assert.equal(entry.accounts[2].credit_in_account_currency.float, 30);
});

test('journal entry links filter accounts and series as before', async () => {
  const JournalEntryAccount = getModel('JournalEntryAccount');
  assert.deepEqual(await JournalEntryAccount.filters.account(), [
    ['is_group', '=', 0],
  ]);
  assert.deepEqual(await JournalEntry.filters.naming_series(), [
    ['reference_type', '=', 'JournalEntry'],
  ]);
});

test('the journal entry list shows and filters what it did', () => {
  const { columns } = JournalEntry.getListViewSettings(fyo);
  assert.deepEqual(
    columns.map((column) =>
      typeof column === 'string' ? column : column.fieldname
    ),
    ['name', 'status', 'posting_date', 'voucher_type', 'cheque_no']
  );

  const filters = getFilterFields(getSchema('JournalEntry').fields, columns);
  assert.deepEqual(
    filters.map(({ fieldname }) => fieldname).sort(),
    previousForms.listFilters.JournalEntry
  );
  // A journal entry has no status; its badge draws from its docstatus.
  assert.equal(
    filters.some(({ fieldname }) => fieldname === 'status'),
    false
  );
});
