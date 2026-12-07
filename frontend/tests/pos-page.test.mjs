import assert from 'node:assert/strict';
import { test } from 'node:test';
import { POS, router } from './helpers/frappe.mjs';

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
