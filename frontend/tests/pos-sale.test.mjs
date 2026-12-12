import assert from 'node:assert/strict';
import { afterEach, test } from 'node:test';
import { loadFrappeModels } from './helpers/frappeModels.mjs';
import {
  frappeModels,
  fyo,
  getFrappeDoc,
  posCart,
  posSale as posSaleModule,
  setFormShowsPreviewErrors,
  shallowRef,
} from './helpers/frappe.mjs';

const tea = 'Demo - Tea';
const permissions = shallowRef({
  canChangeRate: true,
  canEditDiscount: true,
  canUseCoupons: true,
});
/** Sales as the server saved them. */
const savedSales = {
  'SINV-0800': { docstatus: 0 },
  'SINV-0900': { docstatus: 1, outstanding_amount: 200 },
  'SINV-0810': { docstatus: 0, outstanding_amount: 100 },
  'SINV-0820': { docstatus: 0, outstanding_amount: 100 },
};
/** What the server's preview gives a held sale now, as its taxes changed since it was held. */
const repricedSales = {
  'SINV-0810': { outstanding_amount: 110 },
  'SINV-0820': { outstanding_amount: 110 },
};

/** Requests the server refuses next, by method name. */
let refusals = {};
let inserted = 0;
const warnings = [];

const requests = await loadFrappeModels(frappeModels, ({ path, body }) => {
  const method = path.endsWith('run_doc_method')
    ? body.method
    : path.split(/[./]/).pop();
  if (refusals[method]) {
    const message = refusals[method];
    delete refusals[method];
    // API v2 errors, and v1 errors for whitelisted methods.
    const serverMessages = JSON.stringify([JSON.stringify({ message })]);
    return {
      status: 417,
      body: {
        errors: [{ type: 'ValidationError', message }],
        exc_type: 'ValidationError',
        _server_messages: serverMessages,
      },
    };
  }

  if (path.includes('/Books Item/')) {
    return { data: { name: tea, is_stock_item: 0, stock_uom: 'Unit' } };
  }

  if (path === '/api/v2/document/Books Sales Invoice') {
    inserted += 1;
    return { data: { ...fill(body), name: `SINV-${1000 + inserted}` } };
  }

  if (body.method === 'get_stock_shortfalls') {
    return { data: [] };
  }

  if (method === 'preview' && repricedSales[body.document.name]) {
    return {
      docs: [{ ...fill(body.document), ...repricedSales[body.document.name] }],
    };
  }

  if (path.endsWith('run_doc_method')) {
    const docstatus = method === 'submit' ? 1 : 0;
    return { docs: [{ ...fill(body.document), docstatus }] };
  }

  const name = path.split('/Books Sales Invoice/')[1];
  if (savedSales[name]) {
    return { data: toSavedSale(name, savedSales[name]) };
  }

  if (method === 'make_mapped_doc') {
    return { message: { ...toSavedSale(), return_against: 'SINV-0900' } };
  }

  if (method === 'get_list') {
    return { message: [] };
  }

  return { data: [] };
});

fyo.singles.AccountingSettings = {};
fyo.onDocumentActionWarning = (warning) => warnings.push(warning);
afterEach(() => {
  refusals = {};
  warnings.length = 0;
});

/** The server fills an empty customer with the POS customer, a sale's accounts and its checks. */
function fill(values) {
  return {
    ...values,
    naming_series: 'SINV-',
    customer: values.customer || 'Walk-in',
    debit_to: 'Debtors',
    make_auto_payment: 0,
    make_auto_stock_transfer: 0,
    items: (values.items ?? []).map((row) => ({
      ...row,
      item_name: row.item_code,
      income_account: 'Sales',
    })),
  };
}

function toSavedSale(name, values = {}) {
  return fill({
    name,
    is_pos: 1,
    // Frappe sends every check of a saved document.
    is_return: 0,
    is_fully_returned: 0,
    redeem_loyalty_points: 0,
    discount_after_tax: 0,
    naming_series: 'SINV-',
    customer: 'Asha',
    posting_date: '2026-10-04',
    items: [
      {
        name: 'row-1',
        item_code: tea,
        qty: 1,
        stock_qty: 1,
        is_free_item: 0,
        is_manual_rate: 0,
      },
    ],
    ...values,
  });
}

/** A POS sale session with a new sale started. */
async function startSale() {
  const session = posSaleModule.usePOSSale(() => permissions.value);
  await session.startSale();
  return session;
}

test('a new sale previews, so the server picks the POS customer, and a cleared customer comes back at once', async () => {
  const session = await startSale();
  assert.equal(session.sale.customer, 'Walk-in');
  assert.equal(session.sale.notInserted, true);

  await session.setCustomer('Asha');
  assert.equal(session.sale.customer, 'Asha');

  await session.setCustomer('');
  assert.equal(session.sale.customer, 'Walk-in');
});

test('a held sale reopened as saved takes the POS customer when its customer is cleared', async () => {
  const session = await startSale();
  await session.resume('SINV-0800');
  assert.equal(session.sale.customer, 'Asha');

  await session.setCustomer('');
  assert.equal(session.sale.customer, 'Walk-in');
});

test('a sale is ready to hold or pay with items and a customer', async () => {
  const session = await startSale();
  assert.equal(session.isReady, false);

  await posCart.addToCart(session.sale, { name: tea }, 1);
  assert.equal(session.isReady, true);

  session.sale.customer = null;
  assert.equal(session.isReady, false);
});

test('a sale offers price lists unless submitted, and coupons as the profile allows', async () => {
  fyo.singles.AccountingSettings = {
    enable_price_list: true,
    enable_discounts_and_margin: true,
    enable_pricing_rule: true,
    enable_coupon_code: true,
  };
  const session = await startSale();
  assert.deepEqual(session.offers, {
    coupon: true,
    loyalty: false,
    priceList: true,
  });
  assert.equal(session.canApplyCoupon, false);

  const allowed = permissions.value;
  permissions.value = { ...allowed, canUseCoupons: false };
  assert.equal(session.offers.coupon, false);
  permissions.value = allowed;

  await session.resume('SINV-0900');
  assert.deepEqual(session.offers, {
    coupon: false,
    loyalty: false,
    priceList: false,
  });
  fyo.singles.AccountingSettings = {};
});

test('holding saves a ready sale once its cart settles, then starts the next sale', async () => {
  const session = await startSale();
  assert.equal(await session.hold(), false);

  const sale = session.sale;
  const adding = posCart.addToCart(sale, { name: tea }, 1);
  assert.equal(await session.hold(), true);
  await adding;

  assert.equal(sale.inserted, true);
  assert.equal(sale.items[0].item_code, tea);
  assert.notEqual(session.sale, sale);
  assert.deepEqual(
    [session.sale.notInserted, session.sale.customer],
    [true, 'Walk-in']
  );
});

test('a hold the server refuses keeps the sale', async () => {
  const session = await startSale();
  await posCart.addToCart(session.sale, { name: tea }, 1);
  const sale = session.sale;
  refusals = { 'Books Sales Invoice': 'Not now' };

  await assert.rejects(session.hold(), /Not now/);
  assert.equal(session.sale, sale);
});

test('a checkout that fails keeps the sale', async () => {
  const session = await startSale();
  await posCart.addToCart(session.sale, { name: tea }, 1);
  const sale = session.sale;
  refusals = { submit: 'Stock ran out' };

  await assert.rejects(session.checkOut(false), /Stock ran out/);
  assert.equal(session.sale, sale);
  assert.deepEqual(warnings, []);
});

test('once a sale is submitted, failures after it only warn and the next sale starts', async () => {
  const session = await startSale();
  await posCart.addToCart(session.sale, { name: tea }, 1);
  const sale = session.sale;
  const steps = [];

  const { invoice } = await session.checkOut(false, [
    async () => steps.push('print'),
    async () => {
      throw new Error('Stock did not refresh');
    },
    async () => {
      steps.push('items');
      refusals = { preview: 'Offline' };
    },
  ]);

  assert.equal(invoice, sale.name);
  assert.equal(sale.isSubmitted, true);
  assert.deepEqual(steps, ['print', 'items']);
  assert.notEqual(session.sale, sale);
  assert.equal(session.sale.notInserted, true);
  assert.equal(warnings.length, 1);
  const [{ doc, action, errors }] = warnings;
  assert.deepEqual(
    [doc, action, errors.map((error) => error.message)],
    [sale, 'submit', ['Stock did not refresh', 'Offline']]
  );
});

test('resuming opens a held draft or a submitted sale to pay, as saved', async () => {
  const session = await startSale();

  await session.resume('SINV-0800');
  assert.deepEqual(
    [session.sale.name, session.sale.isSubmitted, session.sale.dirty],
    ['SINV-0800', false, false]
  );

  await session.resume('SINV-0900');
  assert.deepEqual(
    [session.sale.name, session.sale.isSubmitted, session.checkout.due.float],
    ['SINV-0900', true, 200]
  );
});

test('a held sale takes the amount the server gives now, before its tenders', async () => {
  const session = await startSale();
  await session.resume('SINV-0810');
  assert.deepEqual(
    [session.checkout.due.float, session.sale.dirty],
    [110, false]
  );
});

test('a held sale whose preview failed as it opened takes the new amount as checkout starts', async (t) => {
  const session = await startSale();
  // The POS shows a failed preview as a toast, which node tests cannot show.
  const held = await getFrappeDoc('SalesInvoice', 'SINV-0820');
  setFormShowsPreviewErrors(held, true);
  t.after(() => setFormShowsPreviewErrors(held, false));
  refusals = { preview: 'Offline' };
  await session.resume('SINV-0820');
  assert.equal(session.checkout.due.float, 100);

  await session.checkout.start();
  assert.equal(session.checkout.tenders[0].amount.float, 110);
});

test('a return starts from the sale it returns, and a failed one keeps the sale', async () => {
  const session = await startSale();
  const sale = session.sale;
  refusals = { make_mapped_doc: 'Nothing left to return' };
  await assert.rejects(
    session.startReturn('SINV-0900'),
    /Nothing left to return/
  );
  assert.equal(session.sale, sale);

  requests.length = 0;
  await session.startReturn('SINV-0900');
  assert.deepEqual(
    [session.sale.isReturn, session.sale.notInserted],
    [true, true]
  );
});
