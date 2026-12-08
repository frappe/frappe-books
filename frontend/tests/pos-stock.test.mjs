import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { loadFrappeModels } from './helpers/frappeModels.mjs';
import { frappeModels, pos, posStock } from './helpers/frappe.mjs';

const item = 'Demo - Coffee Beans';
const flour = 'Demo - Flour';
const batch = 'DEMO-COFFEE-2026';
const inventory = 'POS Counter';

const items = {
  [item]: { is_stock_item: 1, has_batch_no: 1, stock_uom: 'Unit' },
  [flour]: {
    is_stock_item: 1,
    has_batch_no: 1,
    has_serial_no: 1,
    stock_uom: 'Kg',
    uoms: [{ uom: 'Box' }, { uom: 'Kg' }],
  },
};
const ledger = [
  { warehouse: inventory, actual_qty: 4 },
  { warehouse: 'Warehouse', actual_qty: 128 },
].map((row) => ({ item_code: item, batch_no: batch, ...row }));

let server;
stubServer();
await loadFrappeModels(frappeModels, (request) => server(request));
beforeEach(() => stubServer());

/**
 * Answers the item and stock availability requests from the ledger, with
 * `location` as where POS sales ship from, and a sale's `shortfalls`.
 */
function stubServer({
  location = inventory,
  stock = ledger,
  shortfalls = [],
} = {}) {
  const requests = [];
  const methods = {
    get_stock_location: () => location,
    get_stock_quantities: ({ location, items }) =>
      getSums(stock, location, items),
  };
  server = async ({ path, body }) => {
    requests.push([path.split('/').pop(), body]);
    const name = decodeURIComponent(path.split('/Books Item/')[1] ?? '');
    if (name) {
      return { data: { name, ...items[name] } };
    }

    if (body.method === 'get_stock_shortfalls') {
      return { data: shortfalls };
    }

    const method = methods[path.split('.').pop()];
    return method ? { message: await method(body) } : { data: [] };
  };
  return requests;
}

test('the card and batch quantities use the location the server ships POS sales from', async () => {
  const requests = stubServer();
  assert.equal(await posStock.getPOSInventory(), inventory);
  const quantities = await posStock.getItemQtyMap();
  assert.equal(quantities[item].availableQty, 4);
  assert.equal(quantities[item][batch], 4);
  assert.equal(await posStock.getPOSBatchQuantity(item, batch), 4);
  assert.deepEqual(requests[0], [
    'frappe_books.inventory.availability.get_stock_location',
    { doctype: 'Books Sales Invoice', is_pos: true },
  ]);
});

test('stock sums come from the server at the POS location', async () => {
  const requests = stubServer();
  await posStock.getItemQtyMap();
  assert.deepEqual(requests[1], [
    'frappe_books.inventory.availability.get_stock_quantities',
    { location: inventory },
  ]);
});

test('checkout asks the server for the whole sale’s shortfalls in one request', async () => {
  const requests = stubServer();
  const sale = makeSale([{ item_code: item, batch_no: batch, stock_qty: 2 }]);
  await pos.validateSinv(sale);
  assert.deepEqual(requests, [
    [
      'run_doc_method',
      { method: 'get_stock_shortfalls', document: sale.getMethodDocument() },
    ],
  ]);
});

test('checkout refuses with the server’s first shortfall', async () => {
  const message = (batchNo) =>
    `Insufficient stock for ${item} in ${inventory} for batch ${batchNo}.`;
  stubServer({
    shortfalls: [
      { item_code: item, batch_no: batch, message: message(batch) },
      {
        item_code: item,
        batch_no: 'DEMO-COFFEE-2027',
        message: message('DEMO-COFFEE-2027'),
      },
    ],
  });
  const sale = makeSale([{ item_code: item, batch_no: batch, stock_qty: 2 }]);
  await assert.rejects(pos.validateSinv(sale), {
    name: 'ValidationError',
    message: message(batch),
  });
});

test('a return brings stock back, so checkout asks nothing about it', async () => {
  const requests = stubServer();
  const sale = makeSale([{ item_code: item, batch_no: batch, stock_qty: -2 }], {
    return_against: 'Original Invoice',
  });
  await pos.validateSinv(sale);
  assert.deepEqual(requests, []);
});

test('a row without an item or batch shows no batch stock and asks nothing', async () => {
  assert.equal(await posStock.getPOSBatchQuantity(item, batch), 4);
  const requests = stubServer();
  assert.equal(await posStock.getPOSBatchQuantity(item, undefined), 0);
  assert.equal(await posStock.getPOSBatchQuantity(undefined, batch), 0);
  assert.deepEqual(requests, []);
});

test('checkout validates against the stock the server has now', async () => {
  const sale = makeSale([{ item_code: item, batch_no: batch, stock_qty: 2 }]);
  await pos.validatePOSCheckout(sale);
  stubServer({ shortfalls: [{ message: 'Available: 1; required: 2.' }] });
  await assert.rejects(
    pos.validatePOSCheckout(sale),
    /Available: 1; required: 2/
  );
});

test('a payment retry does not require stock that has already shipped', async () => {
  const requests = stubServer();
  const sale = makeSale([{ item_code: item, batch_no: batch, stock_qty: 2 }], {
    isSubmitted: true,
  });
  await pos.validatePOSCheckout(sale);
  assert.deepEqual(requests, []);
});

test('a cart row reads batch, serial and unit settings from its item', async () => {
  assert.deepEqual(await pos.getPOSRowItem(flour), {
    hasBatch: true,
    hasSerialNumber: true,
    units: ['Kg', 'Box'],
  });
  assert.deepEqual(await pos.getPOSRowItem(undefined), {
    hasBatch: false,
    hasSerialNumber: false,
    units: [],
  });
});

/** The ledger rows that match the warehouse and item filters, as their sums. */
function getSums(stock, location, items) {
  return stock
    .filter((row) => !location || row.warehouse === location)
    .filter((row) => !items || items.includes(row.item_code))
    .map(({ item_code, batch_no, actual_qty }) => ({
      item_code,
      batch_no,
      actual_qty,
    }));
}

/** A POS sale of the rows, which sends itself for the server's checks. */
function makeSale(items, values = {}) {
  return {
    items,
    ...values,
    getMethodDocument: () => ({ doctype: 'Books Sales Invoice', items }),
  };
}
