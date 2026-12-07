import assert from 'node:assert/strict';
import { test } from 'node:test';
import { POS, fyo, router, toast } from './helpers/frappe.mjs';

router.currentRoute = { value: { fullPath: '/pos' } };

test('save and continue leaves the POS only once the sale is held', async () => {
  const routes = [];
  router.push = async (route) => routes.push(route);
  for (const isHeld of [false, true]) {
    const pos = { holdSale: async () => isHeld };
    await POS.methods.saveAndContinue.call(pos);
  }

  assert.deepEqual(routes, ['/list/SalesInvoice']);
});

test('a return that cannot start says why', async () => {
  const errors = [];
  toast.error = (message) => errors.push(message);
  const posSale = {
    startReturn: async () => {
      throw new Error('SINV-0900 has nothing left to return');
    },
  };

  await POS.methods.startReturn.call({ posSale }, 'SINV-0900');
  assert.deepEqual(errors, ['SINV-0900 has nothing left to return']);
});

test('the POS loads once as it first opens, and again each time it comes back', async () => {
  const loads = [];
  const pos = {
    setShortcuts() {},
    addQuickQtyListeners() {},
    loadPOS: async () => loads.push('load'),
    posProfile: { warehouse: 'Stores' },
  };
  fyo.singles.POSSettings = { cash_account: 'Cash', write_off_account: 'Off' };

  // A kept-alive page mounts, then activates.
  await POS.mounted?.call(pos);
  await POS.activated.call(pos);
  assert.deepEqual(loads, ['load']);

  await POS.activated.call(pos);
  assert.deepEqual(loads, ['load', 'load']);
});
