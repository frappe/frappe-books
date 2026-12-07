import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  afterPause,
  errors,
  evaluateCondition,
  fyo,
  getDocType,
  getFrappeDoc,
  getFrappeDocOrNew,
  loadTestDocTypes,
  manualScheduler,
  newFrappeDoc,
  setFormShowsPreviewErrors,
  setLanguageMapOnTranslationString,
  setPreviewScheduler,
  stubFrappe,
  useBooksDoc,
} from './helpers/frappe.mjs';

const { TestItem } = await loadTestDocTypes();
const MODIFIED = '2026-09-30 10:00:00.123456';

const savedPen = {
  name: 'Pen',
  item_type: 'Product',
  rate: 12.5,
  income_account: 'Sales',
  track_item: 1,
  batch_series: 'PEN-',
  released_on: '2026-09-30 15:30:00',
  modified: MODIFIED,
  uom_conversions: [{ name: 'row-1', uom: 'Box', conversion_factor: 10 }],
};

function stubDocument(doc = savedPen, respond = () => undefined) {
  return stubFrappe(async (request) => {
    const answer = await respond(request);
    if (answer) {
      return answer;
    }

    if (request.method === 'GET') {
      return { data: doc };
    }

    // A preview that fills nothing.
    if (request.path.endsWith('run_doc_method')) {
      return { docs: [request.body.document] };
    }

    return { data: { ...doc, ...request.body, modified: MODIFIED } };
  });
}

const field = (doc, fieldname) => doc.fieldMap[fieldname];

test('a saved document loads with form values and its rows', async () => {
  const requests = stubDocument();
  const pen = await getFrappeDoc('Item', 'Pen');

  assert.equal(requests[0].path, '/api/v2/document/Books Item/Pen');
  assert.equal(pen.rate.float, 12.5);
  assert.equal(pen.track_item, true);
  // Frappe stores datetimes in the system time zone, here UTC+05:30.
  assert.equal(pen.released_on.toISOString(), '2026-09-30T10:00:00.000Z');
  assert.equal(pen.modified, MODIFIED);
  assert.equal(pen.uom_conversions[0].conversion_factor, 10);
  assert.equal(pen.uom_conversions[0].parentdoc, pen);
  assert.equal(pen.dirty, false);
  assert.equal(await getFrappeDoc('Item', 'Pen'), pen);
});

test('a missing document is not found', async () => {
  stubFrappe(() => ({
    status: 404,
    body: { errors: [{ type: 'DoesNotExistError', message: 'Not found' }] },
  }));
  await assert.rejects(getFrappeDoc('Item', 'Nothing'), errors.NotFoundError);
});

test('a missing document opens a new one, but other load errors surface', async () => {
  stubFrappe(() => ({
    status: 404,
    body: { errors: [{ type: 'DoesNotExistError', message: 'Not found' }] },
  }));
  const created = await getFrappeDocOrNew('Item', 'Nothing');
  assert.ok(created.notInserted);

  stubFrappe(() => ({
    status: 500,
    body: { errors: [{ message: 'Server unavailable' }] },
  }));
  await assert.rejects(
    getFrappeDocOrNew('Item', 'Unreachable'),
    /Server unavailable/
  );
});

test('a form opened as new asks the server for no record', async () => {
  const requests = stubFrappe(() => ({}));
  const created = await getFrappeDocOrNew('Item', 'new');

  assert.ok(created.notInserted);
  assert.equal(requests.filter(({ method }) => method === 'GET').length, 0);
});

test('depends_on, read_only_depends_on and mandatory_depends_on apply to the form', async () => {
  const item = newFrappeDoc('Item', { item_type: 'Service' });
  const trackItem = field(item, 'track_item');
  const batchSeries = field(item, 'batch_series');
  assert.equal(item.getFieldState(trackItem).hidden, true);

  await item.set('item_type', 'Product');
  assert.equal(item.getFieldState(trackItem).hidden, false);
  assert.equal(item.getFieldState(batchSeries).readOnly, false);
  assert.equal(item.getFieldState(batchSeries).required, false);

  await item.set('track_item', true);
  assert.equal(item.getFieldState(batchSeries).readOnly, true);
  assert.equal(item.getFieldState(batchSeries).required, true);
  assert.ok(item.missingFields.includes(batchSeries));

  stubDocument({ ...savedPen, track_item: 0 });
  const untracked = await getFrappeDoc('Item', 'Untracked');
  assert.equal(
    untracked.getFieldState(field(untracked, 'track_item')).hidden,
    true
  );
});

test('a missing required value is reported in the user’s language', async () => {
  const doc = newFrappeDoc('Item');
  const field = doc.schema.fields.find(({ required }) => required);
  setLanguageMapOnTranslationString({
    '${0} is required': { translation: '${0} est obligatoire' },
  });
  try {
    await assert.rejects(doc._validateField(field, null), {
      message: `${field.label} est obligatoire`,
    });
  } finally {
    setLanguageMapOnTranslationString(undefined);
  }
});

test('form conditions read the document status, as Frappe forms do', () => {
  const order = newFrappeDoc('Order', { customer: 'Acme' });
  assert.equal(
    evaluateCondition('eval:!doc.docstatus', order.getEvalDoc()),
    true
  );
  order.docstatus = 1;
  assert.equal(
    evaluateCondition('eval:!doc.docstatus', order.getEvalDoc()),
    false
  );
});

test('conditions read amounts as numbers and the docstatus, as Frappe forms do', () => {
  const nib = newFrappeDoc('Item', { name: 'Nib', rate: fyo.pesa(0) });
  const order = newFrappeDoc('Order', { amount: fyo.pesa(2.5), docstatus: 1 });

  assert.deepEqual([nib.getEvalDoc().rate, nib.getEvalDoc().docstatus], [0, 0]);
  assert.deepEqual(
    [order.getEvalDoc().amount, order.getEvalDoc().docstatus],
    [2.5, 1]
  );
});

test('a new document is inserted whole; its rows go without client names', async () => {
  const requests = stubDocument(savedPen);
  const item = newFrappeDoc('Item', { name: 'Pen', income_account: 'Sales' });
  await item.append('uom_conversions', { uom: 'Box', conversion_factor: 10 });
  const saved = [];
  item.once('afterSync', () => saved.push(item.name));

  await item.sync();

  const insert = requests.find(({ path }) => path.endsWith('/Books Item'));
  assert.equal(insert.method, 'POST');
  assert.equal(insert.body.name, 'Pen');
  assert.equal(insert.body.income_account, 'Sales');
  assert.equal(insert.body.track_item, 0);
  assert.equal('modified' in insert.body, false);
  assert.deepEqual(insert.body.uom_conversions, [
    { uom: 'Box', conversion_factor: 10 },
  ]);
  assert.deepEqual(saved, ['Pen']);
  assert.equal(item.inserted, true);
  assert.equal(item.dirty, false);
});

test('a save sends the whole document with the modified time Frappe checks', async () => {
  const requests = stubDocument();
  const pen = await getFrappeDoc('Item', 'Pen', { refresh: true });
  await pen.set('rate', fyo.pesa(15));
  await pen.append('uom_conversions', { uom: 'Crate', conversion_factor: 20 });

  await pen.sync();

  const update = requests.find(({ method }) => method === 'PUT');
  assert.equal(update.path, '/api/v2/document/Books Item/Pen');
  assert.equal(update.body.modified, MODIFIED);
  assert.equal(Number(update.body.rate), 15);
  assert.equal(update.body.released_on, '2026-09-30 15:30:00.000');
  assert.deepEqual(
    update.body.uom_conversions.map((row) => row.name),
    ['row-1', undefined]
  );
});

test('a stale save shows as a conflict', async () => {
  stubDocument(savedPen, ({ method }) =>
    method === 'PUT'
      ? {
          status: 417,
          body: {
            errors: [{ type: 'TimestampMismatchError', message: 'Stale' }],
          },
        }
      : undefined
  );
  const pen = await getFrappeDoc('Item', 'Pen', { refresh: true });
  await pen.set('rate', fyo.pesa(16));
  await assert.rejects(
    pen.sync(),
    staleError(
      'Books Item Pen changed after it was opened. Reload and try again.'
    )
  );
});

test('a stale submit says the document changed, as a stale save does', async () => {
  const saved = { name: 'ORD-3', customer: 'Acme', modified: MODIFIED };
  stubDocument(saved, ({ path }) =>
    path.endsWith('run_doc_method')
      ? {
          status: 417,
          body: {
            errors: [{ type: 'TimestampMismatchError', message: 'Stale' }],
          },
        }
      : undefined
  );
  const order = await getFrappeDoc('Order', 'ORD-3');
  await assert.rejects(
    order.submit(),
    staleError(
      'Books Order ORD-3 changed after it was opened. Reload and try again.'
    )
  );
});

/** A conflict, worded as /books worded a stale copy. */
function staleError(message) {
  return (error) =>
    error instanceof errors.ConflictError && error.message === message;
}

test('edits preview once, after they pause', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout'] });
  setPreviewScheduler(afterPause);
  t.after(() => setPreviewScheduler(manualScheduler));
  const requests = stubDocument();
  const item = newFrappeDoc('Item', { name: 'Oolong' });

  await item.set('item_type', 'Product');
  t.mock.timers.tick(200);
  await item.set('rate', fyo.pesa(3));
  t.mock.timers.tick(299);
  assert.equal(requests.length, 0);

  t.mock.timers.tick(1);
  await item.whenFilled();
  assert.deepEqual(
    requests.map(({ body }) => body.method),
    ['preview']
  );
});

test('a preview fills what the server fills, again until the user edits it', async () => {
  const previews = [];
  stubDocument(savedPen, ({ path, body }) => {
    if (!path.endsWith('run_doc_method')) {
      return;
    }

    previews.push(body);
    const { document } = body;
    const account = document.item_type === 'Service' ? 'Service' : 'Sales';
    return {
      data: null,
      docs: [
        { ...document, income_account: document.income_account ?? account },
      ],
    };
  });
  const item = newFrappeDoc('Item', { name: 'Tea' });

  await item.set('item_type', 'Product');
  await item.set('rate', fyo.pesa(3));
  await item.whenFilled();
  assert.equal(item.income_account, 'Sales');
  assert.equal(previews.length, 1);
  assert.equal(previews[0].method, 'preview');
  assert.equal(previews[0].document.doctype, 'Books Item');
  assert.equal(previews[0].document.__islocal, 1);

  // The server's value is filled again for the new type.
  await item.set('item_type', 'Service');
  await item.whenFilled();
  assert.equal(item.income_account, 'Service');
  assert.equal('income_account' in previews[1].document, false);

  // The user's own value stays.
  await item.set('income_account', 'Consulting');
  await item.set('item_type', 'Product');
  await item.whenFilled();
  assert.equal(previews.length, 3);
  assert.equal(previews[2].document.income_account, 'Consulting');
  assert.equal(item.income_account, 'Consulting');
});

test('a preview leaves the dates it returns unchanged to the user', async () => {
  const sent = [];
  stubDocument(savedPen, ({ path, body }) => {
    if (path.endsWith('run_doc_method')) {
      sent.push(body.document);
      return { data: null, docs: [{ ...body.document }] };
    }
  });
  const item = newFrappeDoc('Item', {
    name: 'Clock',
    released_on: new Date('2026-09-30T10:00:00.250Z'),
  });

  await item.preview();
  await item.preview();

  assert.equal(sent[1].released_on, '2026-09-30 15:30:00.250');
});

test('a preview is dropped when the values changed meanwhile or the draft is stale', async () => {
  let edit;
  stubDocument(savedPen, async ({ path, body }) => {
    if (!path.endsWith('run_doc_method')) {
      return;
    }

    await edit?.();
    return {
      data: null,
      docs: [{ ...body.document, income_account: 'Sales' }],
    };
  });
  const item = newFrappeDoc('Item', { name: 'Coffee' });
  edit = () => item.set('rate', fyo.pesa(2));
  await item.preview();
  assert.equal(item.income_account, null);

  stubDocument(savedPen, () => ({
    status: 417,
    body: { errors: [{ type: 'TimestampMismatchError', message: 'Stale' }] },
  }));
  await item.preview();
  assert.equal(item.income_account, null);
});

test('a save previews first when the server fills a missing value', async () => {
  const requests = stubDocument(savedPen, ({ path, body }) =>
    path.endsWith('run_doc_method')
      ? { data: null, docs: [{ ...body.document, income_account: 'Sales' }] }
      : undefined
  );
  const item = newFrappeDoc('Item', { name: 'Pencil' });
  await item.sync();
  assert.deepEqual(
    requests.map(({ method, path }) => `${method} ${path}`),
    ['POST /api/v2/method/run_doc_method', 'POST /api/v2/document/Books Item']
  );
  assert.equal(requests[1].body.income_account, 'Sales');
});

test('a save waits for the fills of the last edit', async () => {
  const requests = stubDocument(savedPen, ({ path, body }) => {
    if (path.endsWith('run_doc_method')) {
      const { document } = body;
      // As the server, which fills the account again after a new type.
      const isNewType = body.kwargs.changed.includes('item_type');
      const account = document.item_type === 'Service' ? 'Service' : 'Sales';
      return {
        docs: [
          {
            ...document,
            income_account: isNewType ? account : document.income_account,
          },
        ],
      };
    }
  });
  const item = newFrappeDoc('Item', { name: 'Chai', income_account: 'Sales' });
  await item.set('item_type', 'Service');

  await item.sync();
  assert.deepEqual(
    requests.map(({ path }) => path),
    ['/api/v2/method/run_doc_method', '/api/v2/document/Books Item']
  );
  assert.deepEqual(requests[0].body.kwargs.changed, ['item_type']);
  assert.equal(requests[1].body.income_account, 'Service');
});

test('a started preview resolves after it failed, which its form shows', async (t) => {
  stubDocument(savedPen, ({ path }) =>
    path.endsWith('run_doc_method')
      ? { status: 417, body: { errors: [{ message: 'No rate' }] } }
      : undefined
  );
  const item = newFrappeDoc('Item', { name: 'Mocha', income_account: 'Sales' });
  setFormShowsPreviewErrors(item, true);
  t.after(() => setFormShowsPreviewErrors(item, false));
  await item.set('rate', fyo.pesa(4));

  await item.startPreview();

  assert.equal(item.previewError, 'No rate');
});

test('a save waits for a running preview and takes its fills without another', async () => {
  let release;
  const answered = new Promise((resolve) => (release = resolve));
  const requests = stubDocument(savedPen, async ({ path, body }) => {
    if (path.endsWith('run_doc_method')) {
      await answered;
      return { docs: [{ ...body.document, batch_series: 'LAT-' }] };
    }
  });
  const item = newFrappeDoc('Item', { name: 'Latte', income_account: 'Sales' });
  await item.set('rate', fyo.pesa(4));

  // The edit's pause has passed, so its preview is on its way.
  item.startPreview();
  const saving = item.sync();
  await new Promise((resolve) => setImmediate(resolve));
  release();
  await saving;

  assert.deepEqual(
    requests.map(({ path }) => path),
    ['/api/v2/method/run_doc_method', '/api/v2/document/Books Item']
  );
  assert.equal(requests[1].body.batch_series, 'LAT-');
});

test('a new document previews once its form opens', async () => {
  const requests = stubDocument(savedPen);
  const { doc, load } = useBooksDoc();
  const item = newFrappeDoc('Item', { name: 'Mocha' });

  await load('Item', item.name, true);
  assert.equal(doc.value, item);
  await item.whenFilled();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].body.method, 'preview');
});

test('submit and cancel run the document methods on the client copy', async () => {
  const saved = {
    name: 'ORD-1',
    customer: 'Acme',
    amount: 5,
    docstatus: 0,
    modified: MODIFIED,
    creation: '2026-09-29 09:00:00.654321',
    owner: 'clerk@example.com',
  };
  const requests = stubDocument(saved, ({ path, body }) => {
    if (!path.endsWith('run_doc_method')) {
      return;
    }

    const docstatus = body.method === 'submit' ? 1 : 2;
    return { data: null, docs: [{ ...body.document, docstatus }] };
  });
  const order = await getFrappeDoc('Order', 'ORD-1');
  assert.equal(order.canSubmit, true);
  const submitted = [];
  fyo.observer.on('submit:Order', (name) => submitted.push(name));

  await order.submit();
  assert.equal(order.submitted, true);
  assert.deepEqual(submitted, ['ORD-1']);
  const submit = requests.at(-1).body;
  assert.equal(submit.method, 'submit');
  assert.deepEqual(
    [submit.document.doctype, submit.document.name, submit.document.modified],
    ['Books Order', 'ORD-1', MODIFIED]
  );
  // Frappe refuses to save a copy whose creation or owner differs.
  assert.deepEqual(
    [submit.document.creation, submit.document.owner],
    [saved.creation, saved.owner]
  );
  assert.equal(submit.document.docstatus, 0);

  await order.cancel();
  assert.equal(order.cancelled, true);
  assert.equal(requests.at(-1).body.method, 'cancel');
  // Frappe refuses a copy whose status differs from the one it holds.
  assert.equal(requests.at(-1).body.document.docstatus, 1);
  assert.equal(order.canDelete, true);
});

test('a cancel with linked documents runs the controller method that cancels them first', async () => {
  const saved = {
    name: 'ORD-2',
    customer: 'Acme',
    docstatus: 1,
    modified: MODIFIED,
  };
  const requests = stubDocument(saved, ({ path, body }) =>
    path.endsWith('run_doc_method')
      ? { data: null, docs: [{ ...body.document, docstatus: 2 }] }
      : undefined
  );
  const order = await getFrappeDoc('Order', 'ORD-2');
  const payments = [
    { doctype: 'Books Payment Entry', name: 'PAY-1', docstatus: 1 },
  ];

  await order.cancel(payments);

  const { method, document, kwargs } = requests.at(-1).body;
  assert.equal(method, 'cancel_with_linked_docs');
  assert.equal(document.modified, MODIFIED);
  assert.deepEqual(kwargs, { linked_docs: payments });
  assert.equal(order.cancelled, true);
});

test('a new document leaves its server defaults to the preview until set', async (t) => {
  TestItem.serverDefaults = ['track_item'];
  t.after(() => (TestItem.serverDefaults = []));
  const sent = [];
  stubDocument(savedPen, ({ path, body }) => {
    if (path.endsWith('run_doc_method')) {
      sent.push(body.document);
      return { data: null, docs: [{ ...body.document, track_item: 1 }] };
    }
  });

  const item = newFrappeDoc('Item', { name: 'Kettle' });
  await item.preview();
  const copy = newFrappeDoc('Item', { name: 'Kettle Copy', track_item: false });
  await copy.preview();

  assert.equal('track_item' in sent[0], false);
  assert.equal(item.track_item, true);
  assert.equal(sent[1].track_item, 0);
});

test('a form previews a new document as it opens it, not a saved one', async () => {
  const requests = stubDocument(savedPen, ({ path, body }) =>
    path.endsWith('run_doc_method')
      ? { data: null, docs: [{ ...body.document, income_account: 'Sales' }] }
      : undefined
  );
  const previews = () =>
    requests.filter(({ path }) => path.endsWith('run_doc_method')).length;
  const { doc, load } = useBooksDoc();

  await load('Item', undefined, true);
  await doc.value.whenFilled();
  assert.equal(doc.value.income_account, 'Sales');
  await load('Item', 'Pen');
  await doc.value.whenFilled();

  assert.equal(previews(), 1);
});

test('delete removes the document and tells the lists', async () => {
  const requests = stubDocument(savedPen, ({ method }) =>
    method === 'DELETE' ? { data: 'ok' } : undefined
  );
  const pen = await getFrappeDoc('Item', 'Pen', { refresh: true });
  const deleted = [];
  fyo.observer.on('delete:Item', (name) => deleted.push(name));

  await pen.delete();

  assert.equal(requests.at(-1).method, 'DELETE');
  assert.equal(requests.at(-1).path, '/api/v2/document/Books Item/Pen');
  assert.deepEqual(deleted, ['Pen']);
  await getFrappeDoc('Item', 'Pen');
  assert.equal(requests.at(-1).method, 'GET');
});

test('a failing hook after a delete only warns, as the server deleted the document', async (t) => {
  stubDocument(savedPen, ({ method }) =>
    method === 'DELETE' ? { data: 'ok' } : undefined
  );
  const warnings = [];
  fyo.onDocumentActionWarning = (warning) => warnings.push(warning);
  t.after(() => (fyo.onDocumentActionWarning = undefined));
  const pen = await getFrappeDoc('Item', 'Pen', { refresh: true });
  pen.afterDelete = async () => {
    throw new Error('Lead reload failed');
  };
  const deleted = [];
  fyo.observer.once('delete:Item', (name) => deleted.push(name));

  await pen.delete();

  assert.deepEqual(deleted, ['Pen']);
  assert.deepEqual(
    warnings.map(({ action }) => action),
    ['delete']
  );
});

test('a duplicate copies unsaved edits but not the no_copy fields', async () => {
  stubDocument();
  const pen = await getFrappeDoc('Item', 'Pen', { refresh: true });
  await pen.set('rate', fyo.pesa(20));

  const copy = await pen.duplicate();

  assert.equal(copy.name, 'Pen CPY');
  assert.equal(copy.notInserted, true);
  assert.equal(copy.rate.float, 20);
  assert.equal(copy.released_on, null);
  assert.equal(copy.uom_conversions[0].uom, 'Box');
  assert.notEqual(copy.uom_conversions[0].name, 'row-1');
  assert.equal(await getFrappeDoc('Item', 'Pen CPY'), copy);
});

test('a duplicate leaves out the no_copy fields of its rows too', async (t) => {
  const { meta } = getDocType('Item').tables.uom_conversions;
  const factor = meta.fields.find((f) => f.fieldname === 'conversion_factor');
  factor.no_copy = 1;
  t.after(() => delete factor.no_copy);
  stubDocument();
  const pen = await getFrappeDoc('Item', 'Pen', { refresh: true });

  const copy = await pen.duplicate();

  assert.equal(pen.uom_conversions[0].conversion_factor, 10);
  assert.equal(copy.uom_conversions[0].uom, 'Box');
  // The row's default, not the copied 10.
  assert.equal(copy.uom_conversions[0].conversion_factor, 1);
});

test('typed text keeps its leading and trailing spaces, as Frappe keeps them', async () => {
  const item = newFrappeDoc('Item');
  await item.set('batch_series', '  PEN-  ');

  assert.equal(item.batch_series, '  PEN-  ');
});
