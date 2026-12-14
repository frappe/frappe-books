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
  [tea]: { is_stock_item: 1, stock_uom: 'Unit' },
  [flour]: {
    is_stock_item: 1,
    has_serial_no: 1,
    stock_uom: 'Kg',
    uoms: [{ uom: 'Gram', conversion_factor: 0.001 }],
  },
  [coffee]: { is_stock_item: 1, has_batch_no: 1, stock_uom: 'Unit' },
  [rice]: { is_stock_item: 1, stock_uom: 'Kg' },
  [sugar]: { is_stock_item: 1, stock_uom: 'Kg' },
  [service]: { is_stock_item: 0, stock_uom: 'Unit' },
};

/** What the POS location has, by item or by `item|batch`. */
let stock = {};
/** A message the server's next preview refuses with, and its error type if not a validation one. */
let refusal;
let refusalType;
/** A message the server refuses a checked row's price with. */
let priceRefusal;
/** The free row a pricing rule adds to each preview, if any. */
let freeRow;
/** The network goes down as the server refuses that preview. */
let isGoingOffline = false;
let isOffline = false;
/** Runs as the server checks a row's stock, like a preview answered meanwhile. */
let onStockCheck;
/** Runs as the server answers any request. */
let onRequest;
const sales = [];
const requests = await loadFrappeModels(
  frappeModels,
  ({ path, params, body }) => {
    if (isOffline) {
      return { status: 502, body: {} };
    }

    onRequest?.();
    const name = decodeURIComponent(path.split('/Books Item/')[1] ?? '');
    if (name) {
      return { data: { name, ...items[name] } };
    }

    if (path.endsWith('/document/Books Item')) {
      const [[, , name]] = params.filters;
      return { data: [{ name, ...items[name] }] };
    }

    if (path.endsWith('.get_stock_location')) {
      return { message: 'POS Counter' };
    }

    if (path.endsWith('run_doc_method')) {
      return previewSale(body.document, body.kwargs);
    }

    return { data: [] };
  }
);
afterEach(() => sales.forEach((sale) => clearTimeout(sale._previewTimer)));

test('a card tap and a stepper add the unit the cart shows', async () => {
  stock = { [tea]: 100 };
  setUOMConversions(true);
  const sale = makeSale([
    {
      item_code: tea,
      stock_uom: 'Unit',
      uom: 'Box',
      conversion_factor: 12,
      qty: 1,
      stock_qty: 12,
    },
  ]);
  const [row] = sale.items;
  await posCart.addToCart(sale, { name: tea }, 1);
  await posCart.stepCartQuantity(row, 1);
  assert.deepEqual([row.qty, row.stock_qty], [3, 36]);
  assert.equal(posCart.getCartRowQuantity(row), 3);

  setUOMConversions(false);
  const plain = makeSale([{ item_code: tea, stock_qty: 1 }]);
  await posCart.addToCart(plain, { name: tea }, 1);
  await posCart.stepCartQuantity(plain.items[0], 1);
  assert.equal(plain.items[0].stock_qty, 3);
});

test('a scale quantity is in the stock unit, whatever unit its row shows', async () => {
  stock = { [rice]: 10 };
  setUOMConversions(true);
  const sale = makeSale([
    {
      item_code: rice,
      stock_uom: 'Kg',
      uom: 'Gram',
      conversion_factor: 0.001,
      qty: 250,
      stock_qty: 0.25,
    },
  ]);
  const [row] = sale.items;
  await posCart.addToCart(sale, { name: rice }, 0.5, { isStockQuantity: true });
  assert.deepEqual([row.qty, row.stock_qty], [750, 0.75]);

  setUOMConversions(false);
  await posCart.addToCart(sale, { name: rice }, 0.5, { isStockQuantity: true });
  assert.equal(row.stock_qty, 1.25);
});

test('every quantity or unit change goes to the server, which picks serial numbers again', async () => {
  stock = { [flour]: 10 };
  setUOMConversions(false);
  const changes = [
    (row) => posCart.addToCart(row.parentdoc, { name: flour }, 1),
    (row) => posCart.stepCartQuantity(row, 1),
    (row) => posCart.setCartQuantity(row, 3),
    (row) => posCart.setPOSRowValue(row, 'stock_qty', 3),
    (row) => posCart.setCartUnit(row, 'Kg'),
  ];
  for (const change of changes) {
    const sale = makeSale([
      { item_code: flour, stock_uom: 'Kg', stock_qty: 2, serial_no: 'S1\nS2' },
    ]);
    const [row] = sale.items;
    await change(row);
    await sale.whenFilled();
    const edited = getLastChanged().filter((field) =>
      field.startsWith(`items.${row.name}.`)
    );
    assert.ok(edited.length, String(change));
    assert.equal(getLastSentRow().serial_no, 'S1\nS2', String(change));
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
    sale.items.map((row) => [row.batch_no, row.stock_qty]),
    [[batch, 3]]
  );

  await assert.rejects(
    posCart.addToCart(sale, { name: coffee }, 2, { batch }),
    /POS Counter for batch DEMO-COFFEE-2026.*Available: 4; required: 5/
  );
  assert.equal(sale.items[0].stock_qty, 3);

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
  const [row] = makeSale([
    { item_code: coffee, batch_no: batch, stock_qty: 2 },
  ]).items;

  await assert.rejects(
    posCart.setCartBatch(row, other),
    /batch DEMO-COFFEE-2027.*Available: 1; required: 2/
  );
  assert.equal(row.batch_no, batch);
  await assert.rejects(posCart.setCartBatch(row, ''), /select a batch/);
  assert.equal(row.batch_no, batch);

  stock[`${coffee}|${other}`] = 2;
  await posCart.setCartBatch(row, other);
  assert.equal(row.batch_no, other);
  assert.equal(getLastSentRow().batch_no, other);

  // A return brings stock back, so its batch needs none, even one sold below zero.
  stock = { [`${coffee}|${other}`]: -5 };
  const [returned] = makeSale(
    [{ item_code: coffee, batch_no: batch, stock_qty: -1 }],
    { return_against: 'SINV-1001' }
  ).items;
  await posCart.setCartBatch(returned, other);
  assert.equal(returned.batch_no, other);
  await assert.rejects(posCart.setCartBatch(returned, ''), /select a batch/);
  assert.equal(returned.batch_no, other);
});

test('a cart quantity is checked by the stock quantity it converts to, and restored when refused', async () => {
  stock = { [tea]: 4 };
  setUOMConversions(true);
  const sale = makeSale([
    {
      item_code: tea,
      uom: 'Box',
      conversion_factor: 2,
      qty: 1,
      stock_qty: 2,
    },
  ]);
  const [row] = sale.items;
  await posCart.setCartQuantity(row, 2);
  assert.deepEqual([row.qty, row.stock_qty], [2, 4]);

  await assert.rejects(
    posCart.addToCart(sale, { name: tea }, 1),
    /Demo - Tea in POS Counter. Available: 4; required: 6/
  );
  assert.deepEqual([row.qty, row.stock_qty], [2, 4]);
});

test('a cart quantity the server refuses is restored', async () => {
  stock = { [tea]: 10 };
  setUOMConversions(true);
  const sale = makeSale([
    { item_code: tea, uom: 'Unit', conversion_factor: 1, qty: 2, stock_qty: 2 },
  ]);
  const [row] = sale.items;
  await assert.rejects(
    posCart.setCartQuantity(row, 0.5),
    /must be a whole number of Unit/
  );
  assert.deepEqual([row.qty, row.stock_qty], [2, 2]);
});

test('a cart edit of a sale changed elsewhere is undone, not left unchecked', async (t) => {
  stock = { [tea]: 10 };
  setUOMConversions(false);
  const [row] = makeSale([{ item_code: tea, stock_qty: 1 }]).items;
  refusal = 'Stale';
  refusalType = 'TimestampMismatchError';
  t.after(() => (refusalType = undefined));

  await assert.rejects(
    posCart.setCartQuantity(row, 2),
    /changed after it was opened/
  );
  assert.equal(row.stock_qty, 1);
});

test('a cart quantity must be above zero, and a return takes it back', async () => {
  stock = { [tea]: 10 };
  setUOMConversions(false);
  const [row] = makeSale([{ item_code: tea, stock_qty: 1 }]).items;
  for (const change of [
    () => posCart.setCartQuantity(row, 0),
    () => posCart.setCartQuantity(row, -1),
  ]) {
    await assert.rejects(change(), /greater than zero/);
  }
  await posCart.stepCartQuantity(row, -1);
  assert.equal(row.stock_qty, 1);

  // The server signs a return's quantities.
  const [returned] = makeSale([{ item_code: tea, stock_qty: -1 }], {
    return_against: 'SINV-1001',
  }).items;
  await posCart.setCartQuantity(returned, 3);
  await posCart.stepCartQuantity(returned, 1);
  assert.deepEqual(
    [returned.stock_qty, posCart.getCartRowQuantity(returned)],
    [-4, 4]
  );
});

test('a new cart row needs its item in stock and leaves its price to the server', async () => {
  stock = {};
  setUOMConversions(true);
  const sale = makeSale();
  await assert.rejects(
    posCart.addToCart(sale, { name: tea }, 1),
    /^ValidationError: Insufficient stock for Demo - Tea in POS Counter\. Available: 0; required: 1\.$/
  );
  assert.equal(sale.items.length, 0);

  await posCart.addToCart(sale, { name: service }, 2);
  const sent = getSentRow(sale);
  assert.deepEqual([sent.item_code, sent.qty], [service, 2]);
  const row = sale.items[0].name;
  assert.deepEqual(getLastChanged(), [
    'items',
    `items.${row}.item_code`,
    `items.${row}.qty`,
  ]);
});

test('a cart edit needs stock for the free rows pricing adds with it', async () => {
  stock = { [tea]: 2 };
  setUOMConversions(false);
  freeRow = { item_code: tea, qty: 1, stock_qty: 1 };
  const sale = makeSale();
  try {
    await assert.rejects(
      posCart.addToCart(sale, { name: tea }, 2),
      /Available: 2; required: 3\./
    );
    assert.equal(sale.items.length, 0);
  } finally {
    freeRow = undefined;
  }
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
    sale.items.map((row) => row.stock_qty),
    [2]
  );

  const [row] = sale.items;
  await Promise.all([
    posCart.stepCartQuantity(row, -1),
    posCart.stepCartQuantity(row, 1),
  ]);
  assert.equal(row.stock_qty, 2);
});

test('the item badge and the cart total count what the cart shows', () => {
  setUOMConversions(true);
  const sale = makeSale([
    {
      item_code: tea,
      uom: 'Box',
      conversion_factor: 12,
      qty: 2,
      stock_qty: 24,
    },
    { item_code: tea, qty: 1, stock_qty: 1, is_free_item: true },
    { item_code: flour, qty: 0.5, stock_qty: 0.5 },
  ]);
  assert.deepEqual(posCart.getQuantityByItem(sale), { [tea]: 2, [flour]: 0.5 });
  assert.equal(posCart.getTotalQuantity(sale.items), 3.5);

  const returned = makeSale([{ item_code: tea, qty: -2, stock_qty: -2 }], {
    return_against: 'SINV-1001',
  });
  assert.equal(posCart.getTotalQuantity(returned.items), 2);
});

test('a cart row needs a serial number for each unit, blank lines aside', async () => {
  const [row] = makeSale([{ item_code: flour, stock_qty: 2 }]).items;
  await assert.rejects(
    posCart.setCartSerialNumbers(row, 'S1\n'),
    /^ValidationError: Need 2 Serial Numbers for Item Demo - Flour. You have provided 1$/
  );
  assert.equal(row.serial_no, null);
  await posCart.setCartSerialNumbers(row, 'S1\nS2\n');
  assert.equal(row.serial_no, 'S1\nS2\n');
});

test('a cart discount edit goes to the server, which keeps a percentage or an amount per unit', async () => {
  const sale = makeSale([{ item_code: tea, stock_qty: 1 }]);
  const [row] = sale.items;
  row.discount_percentage = 10;
  await posCart.setPOSRowValue(row, 'discount_amount', fyo.pesa(5));
  assert.deepEqual(
    [row.discount_percentage, row.discount_amount.float],
    [10, 5]
  );
  assert.deepEqual(getLastChanged(), [
    'items',
    `items.${row.name}.discount_amount`,
  ]);
});

test('a rate or discount the server price check refuses is undone', async (t) => {
  const [row] = makeSale([
    { item_code: tea, stock_qty: 1, price_list_rate: 40 },
  ]).items;
  priceRefusal = 'Item discount amount cannot exceed the row rate.';
  t.after(() => (priceRefusal = undefined));

  await assert.rejects(
    posCart.setPOSRowValue(row, 'discount_amount', fyo.pesa(50)),
    /cannot exceed the row rate/
  );
  assert.equal(row.discount_amount.float, 0);
  // The server checks the row as its preview of the sale as edited.
  const check = requests.findLast(({ body }) => body.kwargs?.check_row);
  assert.equal(check.body.kwargs.check_row, row.name);
  assert.ok(
    check.body.kwargs.changed.includes(`items.${row.name}.discount_amount`)
  );
});

test('every cashier edit waits for the server, and a refused one leaves the row as it was', async () => {
  stock = { [flour]: 10 };
  setUOMConversions(false);
  const edits = [
    ['uom', (row) => posCart.setCartUnit(row, 'Kg')],
    [
      'price_list_rate',
      (row) => posCart.setPOSRowValue(row, 'price_list_rate', fyo.pesa(30)),
    ],
    [
      'discount_amount',
      (row) => posCart.setPOSRowValue(row, 'discount_amount', fyo.pesa(5)),
    ],
    [
      'discount_percentage',
      (row) => posCart.setPOSRowValue(row, 'discount_percentage', 10),
    ],
    ['serial_no', (row) => posCart.setCartSerialNumbers(row, 'S3\nS4')],
    ['stock_qty', (row) => posCart.setCartQuantity(row, 3)],
  ];
  for (const [field, edit] of edits) {
    const sale = makeSale([
      {
        item_code: flour,
        stock_uom: 'Kg',
        uom: 'Gram',
        stock_qty: 2,
        price_list_rate: 40,
        serial_no: 'S1\nS2',
      },
    ]);
    const [row] = sale.items;
    const before = row[field];
    refusal = 'Not now';
    await assert.rejects(edit(row), /Not now/, field);
    assert.deepEqual(row[field], before, field);

    requests.length = 0;
    await edit(row);
    assert.ok(getLastChanged().includes(`items.${row.name}.${field}`), field);
  }
});

test('an undone edit is not sent as an edit, so a refused rate does not become a typed one', async () => {
  stock = { [flour]: 10 };
  setUOMConversions(false);
  const edits = [
    [
      'price_list_rate',
      (row) => posCart.setPOSRowValue(row, 'price_list_rate', fyo.pesa(30)),
    ],
    ['uom', (row) => posCart.setCartUnit(row, 'Kg')],
  ];
  for (const [field, edit] of edits) {
    const sale = makeSale([
      {
        item_code: flour,
        stock_uom: 'Kg',
        uom: 'Gram',
        stock_qty: 2,
        price_list_rate: 40,
      },
    ]);
    refusal = 'Not now';
    await assert.rejects(edit(sale.items[0]), /Not now/, field);

    requests.length = 0;
    await sale.whenFilled();
    assert.ok(
      !getLastChanged().some((changed) => changed.endsWith(`.${field}`)),
      field
    );
  }
});

test('a refused edit is undone without the server, which may be gone', async (t) => {
  stock = { [flour]: 10 };
  setUOMConversions(false);
  const [row] = makeSale([
    { item_code: flour, stock_uom: 'Kg', uom: 'Gram', stock_qty: 2 },
  ]).items;
  t.after(() => (isGoingOffline = isOffline = false));
  isGoingOffline = true;
  refusal = 'Not now';

  await assert.rejects(posCart.setCartUnit(row, 'Kg'), /Not now/);
  assert.equal(row.uom, 'Gram');
});

test('a quantity refused for stock gives back serial numbers a preview picked for it meanwhile', async () => {
  stock = { [flour]: 3 };
  setUOMConversions(false);
  const [row] = makeSale([
    { item_code: flour, stock_uom: 'Kg', stock_qty: 1, serial_no: 'S1' },
  ]).items;
  onStockCheck = () => (row.serial_no = 'S1\nS2\nS3');

  await assert.rejects(posCart.setCartQuantity(row, 4));
  assert.deepEqual([row.stock_qty, row.serial_no], [1, 'S1']);
});

test('no preview but its check sends a quantity while its stock is checked', async (t) => {
  stock = { [sugar]: 3 };
  setUOMConversions(false);
  const sale = makeSale([{ item_code: sugar, stock_qty: 1 }]);
  let scheduled;
  setPreviewScheduler((preview) => {
    scheduled = preview;
    return () => (scheduled = undefined);
  });
  // Each answer lets a scheduled preview run, as a slow one would.
  onRequest = () => {
    const preview = scheduled;
    scheduled = undefined;
    preview?.();
  };
  t.after(() => {
    onRequest = undefined;
    setPreviewScheduler(manualScheduler);
  });

  await assert.rejects(posCart.setCartQuantity(sale.items[0], 4));
  assert.ok(
    requests.every(
      (request) =>
        getSentQuantity(request) !== 4 || request.body.kwargs?.check_row
    )
  );
});

test('a preview the sale asks for during a stock check waits for the refused edit to be undone', async () => {
  stock = { [tea]: 3 };
  setUOMConversions(false);
  const sale = makeSale([{ item_code: tea, stock_qty: 1 }]);
  let previewing;
  // Like a price list change or loyalty points redeemed meanwhile.
  onStockCheck = () => (previewing = sale.preview());

  await assert.rejects(posCart.setCartQuantity(sale.items[0], 4));
  await previewing;
  assert.equal(getLastSentRow().stock_qty, 1);
});

test('an edit fills its row before another preview asked for while its stock is checked', async () => {
  stock = { [tea]: 10 };
  setUOMConversions(false);
  const sale = makeSale([{ item_code: tea, stock_qty: 1 }]);
  let previewing;
  // Like a coupon applied meanwhile that the server refuses.
  onStockCheck = () => {
    refusal = 'Coupon is not valid';
    previewing = sale.preview({ check_coupons: true }).catch(() => undefined);
  };

  await posCart.setCartQuantity(sale.items[0], 2);
  await previewing;
  const [check, coupon] = requests
    .filter(({ path }) => path.endsWith('run_doc_method'))
    .slice(-2)
    .map(({ body }) => body.kwargs);
  assert.deepEqual(
    [sale.items[0].stock_qty, check.check_row, coupon.check_coupons],
    [2, sale.items[0].name, true]
  );
});

test('a cart edit previews once, the preview its edit timed included', async (t) => {
  stock = { [tea]: 10 };
  setUOMConversions(false);
  const sale = makeSale([{ item_code: tea, stock_qty: 1 }]);
  let scheduled;
  setPreviewScheduler((preview) => {
    scheduled = preview;
    return () => (scheduled = undefined);
  });
  t.after(() => setPreviewScheduler(manualScheduler));
  onStockCheck = () => scheduled?.();
  const previews = countPreviews();

  await posCart.setCartQuantity(sale.items[0], 2);
  assert.deepEqual([countPreviews() - previews, scheduled], [1, undefined]);
});

test('a new row the server refuses is taken off the cart again', async () => {
  stock = { [tea]: 10 };
  setUOMConversions(false);
  const sale = makeSale([{ item_code: flour, stock_qty: 1 }]);
  refusal = 'Not now';
  await assert.rejects(posCart.addToCart(sale, { name: tea }, 1), /Not now/);
  assert.deepEqual(
    sale.items.map((row) => row.item_code),
    [flour]
  );

  await assert.rejects(
    posCart.addToCart(sale, { name: tea }, 0.5),
    /whole number of Unit/
  );
  assert.equal(sale.items.length, 1);
});

test('a removed row goes where it is when its turn comes, and comes back if refused', async () => {
  const sale = makeSale([
    { item_code: tea, stock_qty: 1 },
    { item_code: flour, stock_qty: 1 },
    { item_code: rice, stock_qty: 1 },
  ]);
  const [first, second, third] = sale.items;
  await Promise.all([
    posCart.removeFromCart(first),
    posCart.removeFromCart(third),
    posCart.removeFromCart(first),
  ]);
  assert.deepEqual(sale.items, [second]);
  assert.equal(second.idx, 0);

  sale.items = [second, third];
  third.idx = 1;
  refusal = 'Not now';
  await assert.rejects(posCart.removeFromCart(second), /Not now/);
  assert.deepEqual(
    sale.items.map((row) => [row.item_code, row.idx]),
    [
      [flour, 0],
      [rice, 1],
    ]
  );
});

test('a submitted sale takes no cart change, and a return no new item', async () => {
  stock = { [tea]: 10 };
  setUOMConversions(false);
  const submitted = makeSale([{ item_code: tea, stock_qty: 1 }], {
    docstatus: 1,
  });
  const [row] = submitted.items;
  await assert.rejects(
    posCart.addToCart(submitted, { name: tea }, 1),
    /Cannot add an item to a submitted invoice/
  );
  for (const edit of [
    () => posCart.setCartQuantity(row, 2),
    () => posCart.setPOSRowValue(row, 'discount_percentage', 10),
    () => posCart.removeFromCart(row),
  ]) {
    await assert.rejects(edit(), /Cannot change the items of a submitted/);
  }
  assert.deepEqual(
    [submitted.items.length, row.stock_qty, row.discount_percentage],
    [1, 1, 0]
  );

  const returned = makeSale([{ item_code: tea, stock_qty: -1 }], {
    return_against: 'SINV-1001',
  });
  await assert.rejects(
    posCart.addToCart(returned, { name: tea }, 1),
    /Unable to add an item to the return invoice/
  );
  assert.equal(returned.items.length, 1);
});

test('the cart settles once its queued changes, and those queued meanwhile, are done', async () => {
  stock = { [tea]: 10 };
  setUOMConversions(false);
  const sale = makeSale();
  const taps = [posCart.addToCart(sale, { name: tea }, 1)];
  const settled = posCart
    .whenCartSettled(sale)
    .then(() => sale.items.map((row) => [row.item_code, row.stock_qty]));
  taps.push(posCart.addToCart(sale, { name: tea }, 1));
  taps.push(posCart.addToCart(sale, { name: tea }, 0.5));
  taps.push(posCart.addToCart(sale, { name: service }, 1));

  assert.deepEqual(await settled, [
    [tea, 2],
    [service, 1],
  ]);
  assert.deepEqual(
    (await Promise.allSettled(taps)).map(({ status }) => status),
    ['fulfilled', 'fulfilled', 'rejected', 'fulfilled']
  );
});

function setUOMConversions(isEnabled) {
  fyo.singles.InventorySettings = { enable_uom_conversions: isEnabled };
}

/** A new POS sale with `rows`. */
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

/** The quantity a preview sent for the sale's first row. */
function getSentQuantity({ path, body }) {
  return path.endsWith('run_doc_method')
    ? body.document.items[0]?.stock_qty
    : undefined;
}

/** The previews the server has answered. */
function countPreviews() {
  return requests.filter(({ path }) => path.endsWith('run_doc_method')).length;
}

function getLastPreview() {
  return requests.filter(({ path }) => path.endsWith('run_doc_method')).at(-1)
    .body;
}

/**
 * The server's preview: it derives the quantity a row was not sent, signs a
 * return's quantities, and refuses part of a tea, as its unit is whole, or
 * with the `refusal` set. It refuses what it would of the row a cart edit
 * checks.
 */
function previewSale(document, kwargs = {}) {
  if (refusal) {
    const message = refusal;
    refusal = undefined;
    isOffline = isGoingOffline;
    return refuse(message, refusalType);
  }

  const sign = document.return_against ? -1 : 1;
  const items = document.items.map((row) => {
    const factor = row.conversion_factor || 1;
    const qty = row.qty ?? row.stock_qty / factor;
    const stockQty = row.stock_qty ?? qty * factor;
    return {
      ...row,
      qty: sign * Math.abs(qty),
      stock_qty: sign * Math.abs(stockQty),
    };
  });
  if (
    items.some((row) => row.item_code === tea && !Number.isInteger(row.qty))
  ) {
    return refuse(`Quantity of ${tea} must be a whole number of Unit.`);
  }

  const rowRefusal = kwargs.check_row && checkRow(document, items, kwargs);
  if (rowRefusal) {
    return refuse(rowRefusal);
  }

  // It also fills the checks a preview sends empty.
  const filled = { make_auto_payment: 0, make_auto_stock_transfer: 1 };
  return { docs: [{ ...document, ...filled, items }] };
}

/** The fields whose edit changes what a cart row ships. */
const shippedFields = ['qty', 'stock_qty', 'uom', 'item_code', 'batch_no'];

/**
 * What the server refuses of the checked row: its price, and when what it
 * ships changed, its missing batch and the stock its item and batch need,
 * with the free rows pricing adds.
 */
function checkRow(document, rows, { check_row, changed = [] }) {
  if (priceRefusal) {
    return priceRefusal;
  }

  const row = rows.find(({ name }) => name === check_row);
  const shipsOther = changed.some((field) => {
    const [, name, fieldname] = field.split('.');
    return name === check_row && shippedFields.includes(fieldname);
  });
  if (!row || document.return_against || !shipsOther) {
    return;
  }

  const hook = onStockCheck;
  onStockCheck = undefined;
  hook?.();
  if (items[row.item_code]?.has_batch_no && !row.batch_no) {
    return 'Please select a batch first';
  }

  const free = freeRow ? [{ ...freeRow, is_free_item: 1 }] : [];
  return getShortfalls([...rows, ...free]).find(
    (shortfall) =>
      shortfall.item_code === row.item_code &&
      (shortfall.batch_no ?? '') === (row.batch_no ?? '')
  )?.message;
}

/** The server's answer to a request it refuses with `message`. */
function refuse(message, type = 'ValidationError') {
  return { status: 417, body: { errors: [{ type, message }] } };
}

/** The server's stock shortfalls of the rows at the POS location, with its message. */
function getShortfalls(rows) {
  const required = {};
  for (const row of rows) {
    if (items[row.item_code]?.is_stock_item) {
      const key = row.batch_no
        ? `${row.item_code}|${row.batch_no}`
        : row.item_code;
      const quantity = row.stock_qty ?? row.qty * (row.conversion_factor || 1);
      required[key] = (required[key] ?? 0) + quantity;
    }
  }

  return Object.entries(required)
    .filter(([key, quantity]) => quantity > (stock[key] ?? 0))
    .map(([key, quantity]) => {
      const [item, batch = null] = key.split('|');
      const available = stock[key] ?? 0;
      const batchText = batch ? ` for batch ${batch}` : '';
      return {
        item_code: item,
        batch_no: batch,
        required: quantity,
        available,
        shortfall: quantity - available,
        message: `Insufficient stock for ${item} in POS Counter${batchText}. Available: ${available}; required: ${quantity}.`,
      };
    });
}
