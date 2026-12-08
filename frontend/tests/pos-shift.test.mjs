import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadFrappeModels } from './helpers/frappeModels.mjs';
import {
  frappeModels,
  fyo,
  getSchema,
  newFrappeDoc,
  posShift,
} from './helpers/frappe.mjs';

const OPEN_SHIFT =
  'frappe_books.frappe_books.doctype.books_pos_opening_entry.books_pos_opening_entry.get_open_shift';
const openingShift = {
  name: 'SHIFT-1',
  docstatus: 1,
  period_start_date: '2026-10-01 09:00:00',
  opening_cash: [{ name: 'oc-1', denomination: 100, count: 2 }],
  balance_details: [
    { name: 'oa-1', mode_of_payment: 'Cash', opening_amount: 200 },
  ],
};
let openShift = null;
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));
/** The shift another session opens as a closing is submitted. */
let afterClose;
/** The next open-shift lookup fails. */
let isLookupDown = false;
/** The next preview fails. */
let isPreviewDown = false;

const requests = await loadFrappeModels(frappeModels, (request) => {
  const { path, body } = request;
  if (path === `/api/method/${OPEN_SHIFT}`) {
    if (isLookupDown) {
      isLookupDown = false;
      return { status: 502, body: {} };
    }

    return { message: openShift };
  }

  if (path === '/api/method/frappe.client.get_list') {
    return {
      message: [
        { name: 'Cash', type: 'Cash' },
        { name: 'Till', type: 'Cash' },
        { name: 'Card', type: 'Bank' },
      ],
    };
  }

  if (path.endsWith('/Books POS Opening Entry/SHIFT-1')) {
    return { data: openingShift };
  }

  if (path.endsWith('/Books POS Opening Entry/SHIFT-3')) {
    return { data: { ...openingShift, name: 'SHIFT-3' } };
  }

  if (request.method === 'POST' && path.endsWith('/Books POS Opening Entry')) {
    return { data: { ...body, name: 'SHIFT-2', docstatus: 0 } };
  }

  if (request.method === 'POST' && path.endsWith('/Books POS Closing Entry')) {
    return { data: { ...body, name: 'CLOSE-1', docstatus: 0 } };
  }

  if (path.endsWith('run_doc_method') && isPreviewDown) {
    isPreviewDown = false;
    return { status: 502, body: {} };
  }

  if (path.endsWith('run_doc_method')) {
    const { document } = body;
    if (body.method === 'submit') {
      openShift = afterClose ?? openShift;
      return { docs: [{ ...document, docstatus: 1 }] };
    }

    const isOpening = document.doctype === 'Books POS Opening Entry';
    return {
      docs: [isOpening ? previewOpening(document) : previewClosing(document)],
    };
  }

  return { data: [] };
});

/**
 * The server's opening preview: a new shift starts now, counts each
 * denomination from zero and lists the payment methods; the first row takes
 * the counted cash.
 */
function previewOpening(document) {
  const openingCash = document.opening_cash.length
    ? document.opening_cash
    : [{ name: null, denomination: 50, count: 0 }];
  const [first, ...rest] = document.balance_details.length
    ? document.balance_details
    : [{ name: null, mode_of_payment: 'Cash', opening_amount: 0 }];
  const counted = openingCash.reduce(
    (total, row) => total + Number(row.denomination) * row.count,
    0
  );
  return {
    ...document,
    period_start_date: document.period_start_date ?? '2026-10-01 09:00:00',
    opening_cash: openingCash,
    balance_details: [{ ...first, opening_amount: counted }, ...rest],
  };
}

/** The server's closing preview: the open shift's rows, keeping the rows it was sent. */
function previewClosing(document) {
  const [sent] = document.payment_reconciliation ?? [];
  return {
    ...document,
    pos_opening_entry: 'SHIFT-1',
    payment_reconciliation: [
      {
        name: sent?.name ?? null,
        mode_of_payment: 'Cash',
        opening_amount: 200,
        closing_amount: sent?.closing_amount ?? 0,
        expected_amount: 350,
        difference: (sent?.closing_amount ?? 0) - 350,
      },
    ],
  };
}

test('shift tables show the columns the design shows', () => {
  const columns = Object.fromEntries(
    [
      'OpeningCash',
      'POSOpeningEntryDetail',
      'ClosingCash',
      'POSClosingEntryDetail',
    ].map((schemaName) => [schemaName, getSchema(schemaName).tableFields])
  );
  assert.deepEqual(columns, {
    OpeningCash: ['denomination', 'count'],
    POSOpeningEntryDetail: ['mode_of_payment', 'opening_amount'],
    ClosingCash: ['denomination', 'count'],
    POSClosingEntryDetail: [
      'mode_of_payment',
      'expected_amount',
      'closing_amount',
      'difference',
    ],
  });
});

test('shift table headings show only their labels; the hints are placeholders', () => {
  const fields = ['OpeningCash', 'POSClosingEntryDetail'].flatMap(
    (schemaName) => getSchema(schemaName).fields
  );
  assert.deepEqual(
    fields.filter((field) => field.sub_label).map((field) => field.fieldname),
    []
  );
  assert.equal(
    getSchema('POSClosingEntryDetail').fields.find(
      (field) => field.fieldname === 'expected_amount'
    ).placeholder,
    'Expected Amount'
  );
});

test('a shift shows once it opens and goes once it closes', async () => {
  const shift = posShift.usePOSShift();
  assert.equal(shift.isLoaded, false);

  openShift = null;
  await shift.refresh();
  assert.deepEqual([shift.isLoaded, shift.isOpen], [true, false]);
  assert.equal(shift.openedAt, undefined);

  openShift = 'SHIFT-1';
  await shift.refresh();
  assert.equal(shift.isOpen, true);
  // Frappe sends the opening time in the system time zone, Asia/Kolkata here.
  assert.equal(shift.openedAt.toISOString(), '2026-10-01T03:30:00.000Z');
  assert.equal(shift.openShift.openingCashAmount.float, 200);

  openShift = null;
  await shift.refresh();
  assert.equal(shift.isOpen, false);
  assert.equal(shift.openShift, undefined);
});

test('cash methods are the payment methods of the Cash type, whatever their name', async () => {
  const shift = posShift.usePOSShift();
  await shift.refresh();
  assert.deepEqual(shift.cashMethods, ['Cash', 'Till']);
  assert.deepEqual(Object.keys(shift.methodTypes), ['Cash', 'Till', 'Card']);
});

test('a closing shift shows the server expected amounts and keeps its rows', async () => {
  const closing = newFrappeDoc('POSClosingEntry', {
    closing_cash: [{ denomination: fyo.pesa(100), count: 3 }],
  });
  await closing.preview();
  assert.equal(closing.pos_opening_entry, 'SHIFT-1');

  const [row] = closing.payment_reconciliation;
  assert.equal(row.expected_amount.float, 350);
  row.closing_amount = fyo.pesa(300);
  await closing.closing_cash[0].set('count', 4);
  await closing.preview();
  assert.equal(closing.payment_reconciliation[0], row);
  assert.equal(row.difference.float, -50);
});

test('an opening shift takes its cash amount from the server preview', async () => {
  const opening = newFrappeDoc('POSOpeningEntry', {
    opening_cash: [{ denomination: fyo.pesa(50), count: 3 }],
    balance_details: [{ mode_of_payment: 'Cash', opening_amount: fyo.pesa(0) }],
  });
  requests.length = 0;
  await opening.preview();

  assert.equal(opening.balance_details[0].opening_amount.float, 150);
  const [{ body }] = requests;
  assert.deepEqual(
    [body.method, body.document.doctype],
    ['preview', 'Books POS Opening Entry']
  );
});

test('a new shift counts each cash denomination, with no edit to ask about on unload', async () => {
  const draft = await posShift.usePOSShift().newOpening();
  await draft.whenFilled();

  assert.deepEqual(
    draft.opening_cash.map((row) => [row.denomination.float, row.count]),
    [[50, 0]]
  );
  assert.deepEqual(
    draft.balance_details.map((row) => row.mode_of_payment),
    ['Cash']
  );
  // Earlier tests leave edited documents open, so check this one's own edits.
  assert.equal(draft._edits, 0);
});

test('a new closing starts from the open shift it found, and keeps to it', async (t) => {
  openShift = 'SHIFT-1';
  t.after(() => (openShift = null));
  requests.length = 0;
  const draft = await posShift.usePOSShift().newClosing();
  await draft.whenFilled();

  const preview = requests.find(({ path }) => path.endsWith('run_doc_method'));
  assert.equal(preview.body.document.pos_opening_entry, 'SHIFT-1');
  assert.equal(draft.pos_opening_entry, 'SHIFT-1');
  assert.equal(draft.payment_reconciliation[0].expected_amount.float, 350);
});

test('a closing whose preview fails is refused, as it has nothing to count against', async (t) => {
  openShift = 'SHIFT-1';
  t.after(() => (openShift = null));
  isPreviewDown = true;

  await assert.rejects(posShift.usePOSShift().newClosing());
});

test('a failed refresh does not drop an earlier one that succeeds', async (t) => {
  const shift = posShift.usePOSShift();
  const first = shift.refresh();
  isLookupDown = true;
  t.after(() => (isLookupDown = false));
  const second = shift.refresh();

  await first;
  await assert.rejects(second);
  assert.equal(shift.isLoaded, true);
});

test('a closed shift shows a shift another session opened meanwhile', async (t) => {
  openShift = 'SHIFT-1';
  afterClose = 'SHIFT-3';
  t.after(() => {
    openShift = null;
    afterClose = undefined;
  });
  const shift = posShift.usePOSShift();
  const draft = await shift.newClosing();
  await draft.set('period_end_date', new Date('2026-10-01T18:00:00Z'));

  await shift.submit(draft);
  assert.equal(shift.isOpen, false);
  await settle();
  assert.equal(shift.openShift?.name, 'SHIFT-3');
});

test('a shift closed elsewhere cannot be closed again', async () => {
  await assert.rejects(posShift.usePOSShift().newClosing(), /already closed/);
});

test('a submitted shift draft opens the shift, without asking the server again', async (t) => {
  const shift = posShift.usePOSShift();
  const draft = await shift.newOpening();
  await draft.whenFilled();
  isLookupDown = true;
  t.after(() => (isLookupDown = false));

  await shift.submit(draft);
  assert.deepEqual([draft.name, draft.submitted], ['SHIFT-2', true]);
  assert.equal(shift.isOpen, true);
});

test('the drawer count covers cash methods only, and only with denominations', async () => {
  const shift = posShift.usePOSShift();
  await shift.refresh();
  const counted = (cash, method) => shift.isCounted(cash, method);

  assert.deepEqual(
    [
      counted([{}], 'Till'),
      counted([{}], 'Card'),
      counted([], 'Cash'),
      counted([{}], undefined),
    ],
    [true, false, false, false]
  );
});
