import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { loadFrappeModels } from './helpers/frappeModels.mjs';
import {
  effectScope,
  frappeModels,
  pos,
  posStock,
  shallowRef,
  usePOSBatchQuantity,
} from './helpers/frappe.mjs';

const item = 'Demo - Coffee Beans';
const service = 'Demo - Gift Wrapping';
const flour = 'Demo - Flour';
const tea = 'Demo - Tea';
const batch = 'DEMO-COFFEE-2026';
const inventory = 'POS Counter';

const items = {
  [item]: { track_item: 1, has_batch: 1, unit: 'Unit' },
  [service]: { track_item: 0, has_batch: 0, unit: 'Unit' },
  [tea]: { track_item: 1, has_batch: 0, unit: 'Unit' },
  [flour]: {
    track_item: 1,
    has_batch: 1,
    has_serial_number: 1,
    unit: 'Kg',
    uom_conversions: [{ uom: 'Box' }, { uom: 'Kg' }],
  },
};
const ledger = [
  { location: inventory, quantity: 4 },
  { location: 'Warehouse', quantity: 128 },
].map((row) => ({ item, batch, ...row }));

let server;
stubServer();
await loadFrappeModels(frappeModels, (request) => server(request));
beforeEach(() => stubServer());

/**
 * Answers the item and stock availability requests from the ledger, with
 * `location` as where POS sales ship from.
 */
function stubServer({ location = inventory, stock = ledger } = {}) {
  const requests = [];
  const methods = {
    get_stock_location: () => location,
    get_list: ({ doctype, filters }) =>
      doctype === 'Books Stock Ledger Entry' ? getSums(stock, filters) : [],
    get_sale_shortfalls: (args) => getShortfalls(args.items, stock, location),
  };
  server = async ({ path, body }) => {
    requests.push([path.split('/').pop(), body]);
    const name = decodeURIComponent(path.split('/Books Item/')[1] ?? '');
    if (name) {
      return { data: { name, ...items[name] } };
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

test('stock sums come from the ledger through frappe.client.get_list', async () => {
  const requests = stubServer();
  await posStock.getItemQtyMap([item]);
  assert.deepEqual(requests[1], [
    'frappe.client.get_list',
    {
      doctype: 'Books Stock Ledger Entry',
      fields: ['item', 'batch', { SUM: 'quantity', as: 'quantity' }],
      filters: [
        ['location', '=', inventory],
        ['item', 'in', [item]],
      ],
      group_by: 'item, batch',
      order_by: 'item, batch',
      limit_page_length: 0,
    },
  ]);
});

test('checkout asks the server for the whole sale’s shortfalls in one request', async () => {
  const requests = stubServer();
  const invoice = { items: [{ item, batch, quantity: 2 }] };
  await pos.validateSinv(invoice);
  assert.deepEqual(requests, [
    [
      'frappe_books.inventory.availability.get_sale_shortfalls',
      { items: [{ item, batch, quantity: 2 }], is_pos: true },
    ],
  ]);
});

test('checkout accepts stocked batches and rejects stock held elsewhere', async () => {
  const invoice = { items: [{ item, batch, quantity: 2 }] };
  await pos.validateSinv(invoice);

  stubServer({ location: 'Empty Counter' });
  await assert.rejects(
    pos.validateSinv(invoice),
    /Demo - Coffee Beans in Empty Counter.*Available: 0; required: 2/
  );
});

test('checkout checks the selected batch instead of just total item stock', async () => {
  stubServer({
    stock: [
      { item, batch, location: inventory, quantity: 1 },
      { item, batch: 'DEMO-COFFEE-2027', location: inventory, quantity: 131 },
    ],
  });
  const invoice = { items: [{ item, batch, quantity: 2 }] };
  await assert.rejects(
    pos.validateSinv(invoice),
    /POS Counter for batch DEMO-COFFEE-2026.*Available: 1; required: 2/
  );
});

test('checkout combines repeated item rows, including free items', async () => {
  const invoice = {
    items: [
      { item, batch, quantity: 3 },
      { item, batch, quantity: 2, is_free_item: true },
    ],
  };
  await assert.rejects(
    pos.validateSinv(invoice),
    /batch DEMO-COFFEE-2026.*Available: 4; required: 5/
  );
});

test('an item the POS location has none of is out of stock, the error the server gives first', async () => {
  const invoice = {
    items: [
      { item, batch, quantity: 5 },
      { item: tea, quantity: 1 },
    ],
  };
  await assert.rejects(
    pos.validateSinv(invoice),
    /^ValidationError: Item Demo - Tea is out of stock \(quantity is zero\)$/
  );
});

test('checkout needs no stock of untracked items', async () => {
  const invoice = {
    items: [
      { item: service, quantity: 99 },
      { item, batch, quantity: 2 },
    ],
  };
  await pos.validateSinv(invoice);
});

test('fractional sales and returns do not produce false stock errors', async () => {
  const invoice = { items: [{ item, batch, quantity: 0.5 }] };
  await pos.validateSinv(invoice);
  invoice.return_against = 'Original Invoice';
  invoice.items[0].quantity = -2;
  const requests = stubServer({ stock: [] });
  await pos.validateSinv(invoice);
  assert.deepEqual(requests, []);
});

test('a row without an item or batch shows no batch stock and asks nothing', async () => {
  assert.equal(await posStock.getPOSBatchQuantity(item, batch), 4);
  const requests = stubServer();
  assert.equal(await posStock.getPOSBatchQuantity(item, undefined), 0);
  assert.equal(await posStock.getPOSBatchQuantity(undefined, batch), 0);
  assert.deepEqual(requests, []);
});

test('a cart row shows the stock of its latest batch, whichever read comes back last', async () => {
  const other = 'DEMO-COFFEE-2027';
  stubServer({
    stock: [
      ...ledger,
      { item, batch: other, location: inventory, quantity: 1 },
    ],
  });
  // The first stock read answers only once released.
  const answer = server;
  let release;
  const released = new Promise((resolve) => (release = resolve));
  let reads = 0;
  server = async (request) => {
    if (request.path.endsWith('.get_list') && ++reads === 1) {
      await released;
    }
    return answer(request);
  };

  const row = shallowRef({ item, batch });
  const scope = effectScope();
  const quantity = scope.run(() => usePOSBatchQuantity(() => row.value));
  row.value = { item, batch: other };
  await waitUntil(() => reads === 2);
  await waitUntil(() => quantity.value === 1);
  release();
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.equal(quantity.value, 1);
  scope.stop();
});

test('checkout validates against the stock the server has now', async () => {
  const invoice = { items: [{ item, batch, quantity: 2 }] };
  await pos.validatePOSCheckout(invoice);
  stubServer({ stock: [{ item, batch, location: inventory, quantity: 1 }] });
  await assert.rejects(
    pos.validatePOSCheckout(invoice),
    /Available: 1; required: 2/
  );
});

test('a payment retry does not require stock that has already shipped', async () => {
  const requests = stubServer();
  const invoice = { isSubmitted: true, items: [{ item, batch, quantity: 2 }] };
  await pos.validatePOSCheckout(invoice);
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

/** The ledger rows that match the location and item filters, as their sums. */
function getSums(stock, filters) {
  const values = Object.fromEntries(filters.map(([field, , value]) => [field, value]));
  return stock
    .filter((row) => !values.location || row.location === values.location)
    .filter((row) => !values.item || values.item.includes(row.item))
    .map(({ item, batch, quantity }) => ({ item, batch, quantity }));
}

/** What the rows lack of each tracked item, or batch, at the location, as the server sums them. */
function getShortfalls(rows, stock, location) {
  const required = new Map();
  for (const row of rows.filter((row) => items[row.item]?.track_item)) {
    const key = JSON.stringify([row.item, row.batch ?? '']);
    required.set(key, (required.get(key) ?? 0) + row.quantity);
  }

  return [...required].flatMap(([key, quantity]) => {
    const [item, batch] = JSON.parse(key);
    const available = stock
      .filter((row) => row.location === location && row.item === item)
      .filter((row) => !batch || row.batch === batch)
      .reduce((total, row) => total + row.quantity, 0);
    return quantity > available
      ? [{ item, batch: batch || null, quantity: quantity - available }]
      : [];
  });
}

async function waitUntil(isDone) {
  while (!isDone()) {
    await new Promise((resolve) => setTimeout(resolve));
  }
}
