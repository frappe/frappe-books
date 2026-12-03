import assert from 'node:assert/strict';
import { beforeEach, test } from 'node:test';
import { loadFrappeModels } from './helpers/frappeModels.mjs';
import {
  frappeModels,
  fyo,
  getFrappeDoc,
  newFrappeDoc,
  posDiscounts,
} from './helpers/frappe.mjs';

const {
  canApplyCoupon,
  canRedeemLoyalty,
  isCouponOffered,
  isLoyaltyOffered,
  isPriceListOffered,
  redeemLoyaltyPoints,
} = posDiscounts;

/** Held sales as the server saved them, with what their previews filled. */
const heldSales = {
  'SINV-1001': { party: 'Asha', loyalty_program: 'Gold', points: 40 },
  'SINV-1002': { party: 'Ravi', loyalty_program: null, points: 0 },
};

await loadFrappeModels(frappeModels, ({ path, body }) => {
  if (path.endsWith('run_doc_method')) {
    // Each redeemed point pays 1, on a sale of 30; the server fills the follow-ups it was sent empty.
    const { document } = body;
    const redeemed = document.redeem_loyalty_points
      ? document.loyalty_points
      : 0;
    const filled = { make_auto_payment: 0, make_auto_stock_transfer: 1 };
    return {
      docs: [{ ...document, ...filled, grand_total: 30 - redeemed }],
    };
  }

  const name = decodeURIComponent(path).split('/').pop();
  const held = heldSales[name];
  return held ? { data: toSavedSale(name, held) } : { data: [] };
});

beforeEach(() => {
  fyo.singles.AccountingSettings = {
    enable_coupon_code: true,
    enable_loyalty_program: true,
  };
});

function toSavedSale(name, { party, loyalty_program, points }) {
  return {
    name,
    docstatus: 0,
    is_pos: 1,
    party,
    loyalty_program,
    available_loyalty_points: points,
    items: [{ name: `${name}-1`, item: 'Pen', quantity: 1 }],
  };
}

/** A sale of a Pen to Asha, whose program has 40 points left. */
function makeSale(values = {}) {
  const sale = newFrappeDoc('SalesInvoice', {
    is_pos: true,
    party: 'Asha',
    loyalty_program: 'Gold',
    available_loyalty_points: 40,
    items: [{ item: 'Pen', quantity: 1 }],
    ...values,
  });
  return sale;
}

/** What a profile that applies pricing rules lets the cashier do. */
const permissions = { canUseCoupons: true };

const getGates = (sale) => [
  canApplyCoupon(sale, permissions),
  canRedeemLoyalty(sale),
];

test("a reopened held sale shows its own customer's points", async () => {
  const asha = await getFrappeDoc('SalesInvoice', 'SINV-1001');
  const ravi = await getFrappeDoc('SalesInvoice', 'SINV-1002');

  assert.deepEqual(
    [asha.loyalty_program, asha.available_loyalty_points],
    ['Gold', 40]
  );
  assert.equal(canRedeemLoyalty(asha), true);
  assert.equal(canRedeemLoyalty(ravi), false);
});

const getOffers = (sale) => [
  isCouponOffered(sale, permissions),
  isLoyaltyOffered(sale),
];

test('coupons and loyalty need an open sale with items and a customer', () => {
  assert.deepEqual(getGates(makeSale()), [true, true]);
  assert.deepEqual(getGates(makeSale({ items: [] })), [false, false]);
  assert.deepEqual(getGates(makeSale({ party: '' })), [false, false]);
  // The actions stay on offer, so their toasts can say what is missing.
  assert.deepEqual(getOffers(makeSale({ items: [], party: '' })), [true, true]);

  const submitted = makeSale();
  submitted.docstatus = 1;
  assert.deepEqual(getGates(submitted), [false, false]);
  assert.deepEqual(getOffers(submitted), [false, false]);
});

test('a profile that ignores pricing rules offers no coupons', () => {
  const sale = makeSale();
  assert.equal(isCouponOffered(sale, { canUseCoupons: false }), false);
  assert.equal(canApplyCoupon(sale, { canUseCoupons: false }), false);
});

test('another price list is offered while the sale can change', () => {
  fyo.singles.AccountingSettings = { enable_price_list: true };
  const sale = makeSale();
  assert.equal(isPriceListOffered(sale), true);

  sale.docstatus = 1;
  assert.equal(isPriceListOffered(sale), false);
  fyo.singles.AccountingSettings = {};
  assert.equal(isPriceListOffered(makeSale()), false);
});

test('each gate follows its own feature', () => {
  fyo.singles.AccountingSettings = { enable_coupon_code: true };
  assert.deepEqual(getGates(makeSale()), [true, false]);

  fyo.singles.AccountingSettings = { enable_loyalty_program: true };
  assert.deepEqual(getGates(makeSale()), [false, true]);
});

test('loyalty also needs points to redeem on a sale, not a return', () => {
  const noPoints = makeSale({ available_loyalty_points: 0 });
  const noProgram = makeSale({ loyalty_program: null });

  for (const sale of [noPoints, noProgram]) {
    assert.deepEqual(getGates(sale), [true, false]);
  }
});

test('a return keeps its original prices, so it takes no coupon or points', () => {
  const refund = makeSale({ return_against: 'SINV-0900' });

  assert.deepEqual(getGates(refund), [false, false]);
  assert.deepEqual(getOffers(refund), [false, false]);
});

test('a redemption above the sale total or the points left is refused', async () => {
  const sale = makeSale();
  await assert.rejects(
    redeemLoyaltyPoints(sale, 50),
    /has only 40 available loyalty points/
  );
  await assert.rejects(
    redeemLoyaltyPoints(sale, 35),
    /cannot exceed the invoice total/
  );

  await redeemLoyaltyPoints(sale, 30);
  assert.equal(sale.grand_total.float, 0);
});
