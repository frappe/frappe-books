import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import { loadFrappeModels } from './helpers/frappeModels.mjs';
import {
  frappeModels,
  fyo,
  manualScheduler,
  newFrappeDoc,
  posCart,
  setPreviewScheduler,
} from './helpers/frappe.mjs';

const tea = 'Demo - Tea';
const flour = 'Demo - Flour';
const coffee = 'Demo - Coffee Beans';
const rice = 'Demo - Rice';
const sugar = 'Demo - Sugar';
const service = 'Demo - Gift Wrapping';
const batch = 'DEMO-COFFEE-2026';
const items = {
  [tea]: { track_item: 1, unit: 'Unit' },
  [flour]: { track_item: 1, has_serial_number: 1, unit: 'Kg' },
  [coffee]: { track_item: 1, has_batch: 1, unit: 'Unit' },
  [rice]: { track_item: 1, unit: 'Kg' },
  [sugar]: { track_item: 1, unit: 'Kg' },
  [service]: { track_item: 0, unit: 'Unit' },
};

/** What the POS location has, by item or by `item|batch`. */
let stock = {};
/** Runs as the server answers any request. */
let onRequest;
/** Runs as the server checks stock. */
let onStockCheck;
const sales = [];
const requests = await loadFrappeModels(frappeModels, ({ path, body }) => {
  onRequest?.();
  const name = decodeURIComponent(path.split('/Books Item/')[1] ?? '');
  if (name) {
    return { data: { name, ...items[name] } };
  }

  if (path.endsWith('.get_stock_location')) {
    return { message: 'POS Counter' };
  }

  if (path.endsWith('.get_sale_shortfalls')) {
    onStockCheck?.();
    return { message: getShortfalls(body.items) };
  }

  if (path.endsWith('run_doc_method')) {
    return previewSale(body.document, body.kwargs?.changed);
  }

  return { data: [] };
});
afterEach(() => {
  sales.forEach((sale) => clearTimeout(sale._previewTimer));
  onRequest = undefined;
  onStockCheck = undefined;
});

test('a card tap and a stepper add the unit the cart shows', async () => {
  stock = { [tea]: 100 };
  setUOMConversions(true);
  const sale = makeSale([
    {
      item: tea,
      unit: 'Unit',
      transfer_unit: 'Box',
      unit_conversion_factor: 12,
      transfer_quantity: 1,
      quantity: 12,
    },
  ]);
  const [row] = sale.items;
  await posCart.addToCart(sale, { name: tea }, 1);
  await posCart.stepCartQuantity(row, 1);
  assert.deepEqual([row.transfer_quantity, row.quantity], [3, 36]);
  assert.equal(posCart.getCartRowQuantity(row), 3);

  setUOMConversions(false);
  const plain = makeSale([{ item: tea, quantity: 1 }]);
  await posCart.addToCart(plain, { name: tea }, 1);
  await posCart.stepCartQuantity(plain.items[0], 1);
  assert.equal(plain.items[0].quantity, 3);
});

test('a scale quantity is in the stock unit, whatever unit its row shows', async () => {
  stock = { [rice]: 10 };
  setUOMConversions(true);
  const sale = makeSale([
    {
      item: rice,
      unit: 'Kg',
      transfer_unit: 'Gram',
      unit_conversion_factor: 0.001,
      transfer_quantity: 250,
      quantity: 0.25,
    },
  ]);
  const [row] = sale.items;
  await posCart.addToCart(sale, { name: rice }, 0.5, { isStockQuantity: true });
  assert.deepEqual([row.transfer_quantity, row.quantity], [750, 0.75]);

  setUOMConversions(false);
  await posCart.addToCart(sale, { name: rice }, 0.5, { isStockQuantity: true });
  assert.equal(row.quantity, 1.25);
});

test('every quantity or unit change goes to the server, which picks serial numbers again', async () => {
  stock = { [flour]: 10 };
  setUOMConversions(false);
  const changes = [
    (row) => posCart.addToCart(row.parentdoc, { name: flour }, 1),
    (row) => posCart.stepCartQuantity(row, 1),
    (row) => posCart.setCartQuantity(row, 3),
    (row) => posCart.setPOSRowValue(row, 'quantity', 3),
    (row) => posCart.setCartUnit(row, 'Kg'),
  ];
  for (const change of changes) {
    const sale = makeSale([
      { item: flour, unit: 'Kg', quantity: 2, serial_number: 'S1\nS2' },
    ]);
    const [row] = sale.items;
    await change(row);
    await sale.whenFilled();
    const edited = getLastChanged().filter((field) =>
      field.startsWith(`items.${row.name}.`)
    );
    assert.ok(edited.length, String(change));
    assert.equal(getLastSentRow().serial_number, 'S1\nS2', String(change));
  }
});

test('a batch add merges into its row and restores it when the POS location cannot supply it', async () => {
  stock = { [`${coffee}|${batch}`]: 4 };
  setUOMConversions(false);
  const sale = makeSale();
  await assert.rejects(
    posCart.addToCart(sale, { name: coffee }, 1),
    /select a batch/
  );
  await posCart.addToCart(sale, { name: coffee }, 2, { batch });
  await posCart.addToCart(sale, { name: coffee }, 1, { batch });
  assert.deepEqual(
    sale.items.map((row) => [row.batch, row.quantity]),
    [[batch, 3]]
  );

  await assert.rejects(
    posCart.addToCart(sale, { name: coffee }, 2, { batch }),
    /POS Counter for batch DEMO-COFFEE-2026.*Available: 4; required: 5/
  );
  assert.equal(sale.items[0].quantity, 3);

  stock = {};
  const empty = makeSale();
  await assert.rejects(
    posCart.addToCart(empty, { name: coffee }, 1, { batch }),
    /Available: 0; required: 1/
  );
  assert.equal(empty.items.length, 0);
});

test('a batch change needs the stock of its rows and goes back when the POS location cannot supply it', async () => {
  const other = 'DEMO-COFFEE-2027';
  stock = { [`${coffee}|${batch}`]: 4, [`${coffee}|${other}`]: 1 };
  setUOMConversions(false);
  const [row] = makeSale([{ item: coffee, batch, quantity: 2 }]).items;

  await assert.rejects(
    posCart.setCartBatch(row, other),
    /batch DEMO-COFFEE-2027.*Available: 1; required: 2/
  );
  assert.equal(row.batch, batch);
  await assert.rejects(posCart.setCartBatch(row, ''), /select a batch/);
  assert.equal(row.batch, batch);

  stock[`${coffee}|${other}`] = 2;
  await posCart.setCartBatch(row, other);
  assert.equal(row.batch, other);
  assert.equal(getLastSentRow().batch, other);

  // A return brings stock back, so its batch needs none, even one sold below zero.
  stock = { [`${coffee}|${other}`]: -5 };
  const [returned] = makeSale([{ item: coffee, batch, quantity: -1 }], {
    return_against: 'SINV-1001',
  }).items;
  await posCart.setCartBatch(returned, other);
  assert.equal(returned.batch, other);
  await assert.rejects(posCart.setCartBatch(returned, ''), /select a batch/);
  assert.equal(returned.batch, other);
});

test('a cart quantity is checked by the stock quantity it converts to, and restored when refused', async () => {
  stock = { [tea]: 4 };
  setUOMConversions(true);
  const sale = makeSale([
    {
      item: tea,
      transfer_unit: 'Box',
      unit_conversion_factor: 2,
      transfer_quantity: 1,
      quantity: 2,
    },
  ]);
  const [row] = sale.items;
  await posCart.setCartQuantity(row, 2);
  assert.deepEqual([row.transfer_quantity, row.quantity], [2, 4]);

  await assert.rejects(
    posCart.addToCart(sale, { name: tea }, 1),
    /Demo - Tea in POS Counter. Available: 4; required: 6/
  );
  assert.deepEqual([row.transfer_quantity, row.quantity], [2, 4]);
});

test('a cart quantity the server refuses is restored', async () => {
  stock = { [tea]: 10 };
  setUOMConversions(true);
  const sale = makeSale([
    {
      item: tea,
      transfer_unit: 'Unit',
      unit_conversion_factor: 1,
      transfer_quantity: 2,
      quantity: 2,
    },
  ]);
  const [row] = sale.items;
  await assert.rejects(
    posCart.setCartQuantity(row, 0.5),
    /must be a whole number of Unit/
  );
  assert.deepEqual([row.transfer_quantity, row.quantity], [2, 2]);
});

test('a cart quantity must be above zero, and a return takes it back', async () => {
  stock = { [tea]: 10 };
  setUOMConversions(false);
  const [row] = makeSale([{ item: tea, quantity: 1 }]).items;
  for (const change of [
    () => posCart.setCartQuantity(row, 0),
    () => posCart.setCartQuantity(row, -1),
  ]) {
    await assert.rejects(change(), /greater than zero/);
  }
  await posCart.stepCartQuantity(row, -1);
  assert.equal(row.quantity, 1);

  // The server signs a return's quantities.
  const [returned] = makeSale([{ item: tea, quantity: -1 }], {
    return_against: 'SINV-1001',
  }).items;
  await posCart.setCartQuantity(returned, 3);
  await posCart.stepCartQuantity(returned, 1);
  assert.deepEqual(
    [returned.quantity, posCart.getCartRowQuantity(returned)],
    [-4, 4]
  );
});

test('no preview applies a quantity while its item and stock are checked', async (t) => {
  stock = { [sugar]: 3 };
  setUOMConversions(false);
  // Sugar is in no earlier test, so the check loads the item first.
  const sale = makeSale([{ item: sugar, quantity: 1 }]);
  requests.length = 0;
  let scheduled;
  setPreviewScheduler((preview) => {
    scheduled = preview;
    return () => (scheduled = undefined);
  });
  t.after(() => setPreviewScheduler(manualScheduler));
  // Each answer lets a scheduled preview run, as a slow one would.
  onRequest = () => {
    const preview = scheduled;
    scheduled = undefined;
    preview?.();
  };

  await assert.rejects(posCart.setCartQuantity(sale.items[0], 4));
  onRequest = undefined;
  await sale.whenFilled();
  const sent = getPreviews().map((preview) => preview.document.items[0]);
  assert.ok(sent.length);
  assert.ok(sent.every((row) => row.quantity !== 4));
});

test('a preview the sale asks for during a stock check waits for the refused edit to be undone', async () => {
  stock = { [tea]: 3 };
  setUOMConversions(false);
  const sale = makeSale([{ item: tea, quantity: 1 }]);
  let previewing;
  // Like a price list change or loyalty points redeemed meanwhile.
  onStockCheck = () => (previewing = sale.preview());

  await assert.rejects(posCart.setCartQuantity(sale.items[0], 4));
  await previewing;
  assert.equal(getLastSentRow().quantity, 1);
});

test('a new cart row needs its item in stock and leaves its price to the server', async () => {
  stock = {};
  setUOMConversions(true);
  const sale = makeSale();
  await assert.rejects(
    posCart.addToCart(sale, { name: tea }, 1),
    /^ValidationError: Item Demo - Tea is out of stock/
  );
  assert.equal(sale.items.length, 0);

  requests.length = 0;
  await posCart.addToCart(sale, { name: service }, 2);
  const shortfalls = requests.filter(({ path }) =>
    path.endsWith('.get_sale_shortfalls')
  );
  assert.deepEqual(shortfalls, []);
  const sent = getSentRow(sale);
  assert.deepEqual([sent.item, sent.transfer_quantity], [service, 2]);
  const row = sale.items[0].name;
  assert.deepEqual(sale.getChanged(), [
    'items',
    `items.${row}.item`,
    `items.${row}.transfer_quantity`,
  ]);
});

test('fast taps add to one cart row, within the stock', async () => {
  stock = { [tea]: 2 };
  setUOMConversions(false);
  const sale = makeSale();
  const taps = await Promise.allSettled(
    [1, 2, 3].map(() => posCart.addToCart(sale, { name: tea }, 1))
  );
  assert.deepEqual(
    taps.map(({ status }) => status),
    ['fulfilled', 'fulfilled', 'rejected']
  );
  assert.deepEqual(
    sale.items.map((row) => row.quantity),
    [2]
  );

  const [row] = sale.items;
  await Promise.all([
    posCart.stepCartQuantity(row, -1),
    posCart.stepCartQuantity(row, 1),
  ]);
  assert.equal(row.quantity, 2);
});

test('the item badge and the cart total count what the cart shows', () => {
  setUOMConversions(true);
  const sale = makeSale([
    {
      item: tea,
      transfer_unit: 'Box',
      unit_conversion_factor: 12,
      transfer_quantity: 2,
      quantity: 24,
    },
    { item: tea, transfer_quantity: 1, quantity: 1, is_free_item: true },
    { item: flour, transfer_quantity: 0.5, quantity: 0.5 },
  ]);
  assert.deepEqual(posCart.getQuantityByItem(sale), { [tea]: 2, [flour]: 0.5 });
  assert.equal(posCart.getTotalQuantity(sale.items), 3.5);

  const returned = makeSale(
    [{ item: tea, transfer_quantity: -2, quantity: -2 }],
    {
      return_against: 'SINV-1001',
    }
  );
  assert.equal(posCart.getTotalQuantity(returned.items), 2);
});

test('a cart row needs a serial number for each unit, blank lines aside, and keeps its old ones when refused', async () => {
  const [row] = makeSale([
    { item: flour, quantity: 2, serial_number: 'S0\nS9' },
  ]).items;
  await assert.rejects(
    posCart.setCartSerialNumbers(row, 'S1\n'),
    /^ValidationError: Need 2 Serial Numbers for Item Demo - Flour. You have provided 1$/
  );
  assert.equal(row.serial_number, 'S0\nS9');
  await posCart.setCartSerialNumbers(row, 'S1\nS2\n');
  assert.equal(row.serial_number, 'S1\nS2\n');
});

test('a cart discount edit goes to the server, which discounts by what was typed', async () => {
  const sale = makeSale([{ item: tea, quantity: 1 }]);
  const [row] = sale.items;
  await posCart.setPOSRowValue(row, 'item_discount_amount', fyo.pesa(5));
  assert.equal(row.item_discount_amount.float, 5);
  assert.deepEqual(sale.getChanged(), [
    'items',
    `items.${row.name}.item_discount_amount`,
  ]);
});

test('a cart rate or discount the server refuses at save is refused as typed', async () => {
  const [row] = makeSale([
    { item: tea, quantity: 1, transfer_rate: 40, amount: 40 },
  ]).items;
  for (const [field, value, message] of [
    ['transfer_rate', fyo.pesa(-1), /rate cannot be negative/],
    ['item_discount_percent', 101, /between 0 and 100/],
    ['item_discount_percent', -1, /between 0 and 100/],
    ['item_discount_amount', fyo.pesa(-1), /cannot exceed the row amount/],
  ]) {
    await assert.rejects(
      posCart.setPOSRowValue(row, field, value),
      message,
      field
    );
  }
  assert.deepEqual(
    [
      row.transfer_rate.float,
      row.item_discount_percent ?? 0,
      row.item_discount_amount?.float ?? 0,
    ],
    [40, 0, 0]
  );
});

function setUOMConversions(isEnabled) {
  fyo.singles.InventorySettings = { enable_uom_conversions: isEnabled };
}

/** A new POS sale with `rows`. */
test('a cart discount amount cannot exceed the row amount, as the server checks', async () => {
  const [row] = makeSale([{ item: tea, quantity: 1, amount: 40 }]).items;
  await assert.rejects(
    posCart.setPOSRowValue(row, 'item_discount_amount', fyo.pesa(50)),
    /cannot exceed the row amount/
  );
  await posCart.setPOSRowValue(row, 'item_discount_amount', fyo.pesa(40));
  assert.equal(row.item_discount_amount.float, 40);
});

function makeSale(rows = [], values = {}) {
  const sale = newFrappeDoc('SalesInvoice', {
    is_pos: true,
    items: rows,
    ...values,
  });
  sales.push(sale);
  return sale;
}

/** The sale's first row as its next preview sends it. */
function getSentRow(sale) {
  return sale.getMethodDocument({ keepRowNames: true, clearServerFilled: true })
    .items[0];
}

/** The fields the last preview named as edited. */
function getLastChanged() {
  return getLastPreview().kwargs.changed;
}

/** The first row the last preview sent. */
function getLastSentRow() {
  return getLastPreview().document.items[0];
}

function getLastPreview() {
  return getPreviews().at(-1);
}

function getPreviews() {
  return requests
    .filter(({ path }) => path.endsWith('run_doc_method'))
    .map(({ body }) => body);
}

/**
 * The server's preview: it derives again the quantity that follows an edited
 * one, signs a return's quantities, and refuses part of a tea, as its unit is
 * whole.
 */
function previewSale(document, changed = []) {
  const sign = document.return_against ? -1 : 1;
  const items = document.items.map((row) => {
    const isEdited = (field) => changed.includes(`items.${row.name}.${field}`);
    const factor = row.unit_conversion_factor || 1;
    const sentQuantity = isEdited('transfer_quantity') ? null : row.quantity;
    const sentTransfer = isEdited('quantity') ? null : row.transfer_quantity;
    const transfer_quantity = sentTransfer ?? sentQuantity / factor;
    const quantity = sentQuantity ?? transfer_quantity * factor;
    return {
      ...row,
      transfer_quantity: sign * Math.abs(transfer_quantity),
      quantity: sign * Math.abs(quantity),
    };
  });
  if (
    items.every(
      (row) => row.item !== tea || Number.isInteger(row.transfer_quantity)
    )
  ) {
    // It also fills the checks a preview sends empty.
    const filled = { make_auto_payment: 0, make_auto_stock_transfer: 1 };
    return { docs: [{ ...document, ...filled, items }] };
  }

  const message = `Quantity of ${tea} must be a whole number of Unit.`;
  return {
    status: 417,
    body: { errors: [{ type: 'ValidationError', message }] },
  };
}

/** What the rows lack of each tracked item, or batch, at the POS location. */
function getShortfalls(rows) {
  const required = {};
  for (const { item, batch, quantity } of rows) {
    if (items[item].track_item) {
      const key = batch ? `${item}|${batch}` : item;
      required[key] = (required[key] ?? 0) + quantity;
    }
  }

  return Object.entries(required)
    .filter(([key, quantity]) => quantity > (stock[key] ?? 0))
    .map(([key, quantity]) => {
      const [item, batch = null] = key.split('|');
      return { item, batch, quantity: quantity - (stock[key] ?? 0) };
    });
}
