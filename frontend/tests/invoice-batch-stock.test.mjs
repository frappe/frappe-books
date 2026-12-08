import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadFrappeModels } from './helpers/frappeModels.mjs';
import {
  frappeModels,
  fyo,
  getNewDocValues,
  newFrappeDoc,
} from './helpers/frappe.mjs';

const AVAILABILITY = '/api/method/frappe_books.inventory.availability';
const stock = [
  { item_code: 'Pen', batch_no: 'B1', actual_qty: 2 },
  { item_code: 'Pen', batch_no: 'B2', actual_qty: 0 },
  { item_code: 'Pen', batch_no: null, actual_qty: 5 },
];

/** A request for the stock of each item and batch. */
function isStockSum({ path }) {
  return path === `${AVAILABILITY}.get_stock_quantities`;
}

const requests = await loadFrappeModels(frappeModels, ({ path, body }) => {
  if (path === `${AVAILABILITY}.get_stock_location`) {
    const isPOSSale = body.doctype === 'Books Sales Invoice' && body.is_pos;
    return { message: isPOSSale ? 'Counter' : 'Stores' };
  }

  if (isStockSum({ path })) {
    return { message: stock };
  }

  return { data: [] };
});

function makeRow(values = {}) {
  fyo.singles.InventorySettings = { enable_batches: true };
  const invoice = newFrappeDoc('SalesInvoice', {
    ...values,
    items: [{ item_code: 'Pen', stock_qty: 3 }],
  });
  requests.length = 0;
  return invoice.items[0];
}

/** The locations and items the stock requests asked about. */
function getStockLocations() {
  return requests
    .filter(isStockSum)
    .map(({ body }) => [body.location, body.items]);
}

test('sales batch choices are the batches in stock where the invoice ships from', async () => {
  const row = makeRow();
  const filters = await row.constructor.filters.batch_no(row);
  assert.deepEqual(filters, [['name', 'in', ['B1']]]);
  assert.deepEqual(getStockLocations(), [['Stores', ['Pen']]]);
});

test('a sales row without an item offers no batches and asks for no stock', async () => {
  const row = makeRow();
  row.item_code = undefined;
  const filters = await row.constructor.filters.batch_no(row);
  assert.deepEqual(filters, [['name', 'in', []]]);
  assert.deepEqual(getStockLocations(), []);
});

test('a batch created from a sales row is a new batch of its item', async () => {
  const row = makeRow();
  const { filters, createFilters } = row.constructor;
  // As the Link control picks them.
  const getValues = createFilters?.batch_no ?? filters.batch_no;
  assert.deepEqual(getNewDocValues('Batch', await getValues(row)), {
    item: 'Pen',
  });
});

test('a POS row checks its batch at the POS location', async () => {
  const row = makeRow({ is_pos: true });
  await assert.rejects(
    row.validateBatchQuantity('B1', 3),
    /Batch B1 only has 2 quantity available but 3 is required/
  );
  await row.validateBatchQuantity('B1', 2);
  assert.deepEqual(getStockLocations(), [
    ['Counter', ['Pen']],
    ['Counter', ['Pen']],
  ]);
});

test('returns may use any batch of the item and skip the stock check', async () => {
  const row = makeRow({ return_against: 'SINV-1' });
  assert.deepEqual(await row.constructor.filters.batch_no(row), [
    ['item', '=', 'Pen'],
  ]);
  await row.validateBatchQuantity('B1', 30);
  assert.deepEqual(requests, []);
});

test('a Qty in another unit checks its batch in stock units', async () => {
  const row = makeRow();
  Object.assign(row, {
    batch_no: 'B1',
    uom: 'Box',
    conversion_factor: 2,
  });
  await assert.rejects(
    row.set('qty', 2),
    /Batch B1 only has 2 quantity available but 4 is required/
  );
  await row.set('qty', 1);
});
