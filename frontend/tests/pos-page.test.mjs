import assert from 'node:assert/strict';
import { test } from 'node:test';
import { POS, dialog, fyo, router, toast } from './helpers/frappe.mjs';

router.currentRoute = { value: { fullPath: '/pos' } };

test('save and continue goes on only once the sale is held', async () => {
  const steps = [];
  for (const isHeld of [false, true]) {
    const pos = { holdSale: async () => isHeld };
    await POS.methods.saveAndContinue.call(pos, async () => steps.push(isHeld));
  }

  assert.deepEqual(steps, [true]);
});

test('a sale with items is held or discarded, as the cashier picks, before a return or resumed sale replaces it', async () => {
  const steps = [];
  let actions = [];
  dialog.confirm = (options) => (actions = options.actions);
  const pos = {
    ...POS.methods,
    sinvDoc: { items: [] },
    posSale: {
      startReturn: async () => steps.push('return'),
      resume: async () => steps.push('resume'),
    },
    holdSale: async () => steps.push('hold'),
    clearCart: async () => steps.push('clear'),
    toggleModal() {},
  };

  await pos.startReturn('SINV-0900');
  assert.deepEqual(steps, ['return']);

  pos.sinvDoc = { items: [{ item_code: 'Pen' }] };
  await pos.resumeSale({ name: 'SINV-HELD' });
  assert.deepEqual(steps, ['return']);
  const pick = (label) => actions.find((action) => action.label === label);
  await pick('Save and continue').onClick();
  assert.deepEqual(steps, ['return', 'hold', 'resume']);

  await pos.startReturn('SINV-0900');
  await pick('Discard and continue').onClick();
  assert.deepEqual(steps, ['return', 'hold', 'resume', 'clear', 'return']);
});

test('a return that cannot start says why', async () => {
  const errors = [];
  toast.error = (message) => errors.push(message);
  const posSale = {
    startReturn: async () => {
      throw new Error('SINV-0900 has nothing left to return');
    },
  };

  const pos = { ...POS.methods, posSale, sinvDoc: { items: [] } };
  await pos.startReturn('SINV-0900');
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
