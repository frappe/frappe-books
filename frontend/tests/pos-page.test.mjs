import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadFrappeModels } from './helpers/frappeModels.mjs';
import {
  POS,
  PaymentModal,
  dialog,
  frappeModels,
  toast,
} from './helpers/frappe.mjs';

const refusal = 'SINV-0900 has nothing left to return';
await loadFrappeModels(frappeModels, () => ({
  status: 417,
  body: { errors: [{ type: 'ValidationError', message: refusal }] },
}));

test('save and continue goes on only once the sale is held', async () => {
  const steps = [];
  for (const isHeld of [false, true]) {
    const pos = {
      ...POS.methods,
      sinvDoc: { party: 'Asha', items: [{ item: 'Pen' }] },
      saveOrder: async () => isHeld,
    };
    await pos.saveAndContinue(async () => steps.push(isHeld));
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
    startReturn: async () => steps.push('return'),
    openSale: async () => steps.push('resume'),
    saveOrder: async () => steps.push('hold'),
    clearValues: async () => steps.push('clear'),
  };

  await pos.selectedReturnInvoice('SINV-0900');
  assert.deepEqual(steps, ['return']);

  pos.sinvDoc = { party: 'Asha', items: [{ item: 'Pen' }] };
  await pos.selectedInvoiceName({ name: 'SINV-HELD', docstatus: 0 });
  assert.deepEqual(steps, ['return']);
  const pick = (label) => actions.find((action) => action.label === label);
  await pick('Save and continue').onClick();
  assert.deepEqual(steps, ['return', 'hold', 'resume']);

  await pos.selectedReturnInvoice('SINV-0900');
  await pick('Discard and continue').onClick();
  assert.deepEqual(steps, ['return', 'hold', 'resume', 'clear', 'return']);
});

test('a return that cannot start says why', async () => {
  const errors = [];
  toast.error = (message) => errors.push(message);
  const pos = { ...POS.methods, sinvDoc: { items: [] } };

  await pos.selectedReturnInvoice('SINV-0900');
  assert.deepEqual(errors, [refusal]);
});

test('a payment that fails to start says why', async () => {
  const errors = [];
  toast.error = (message) => errors.push(message);
  const posCheckout = {
    start: async () => {
      throw new Error('Payment methods could not load');
    },
  };

  PaymentModal.watch.openModal.call({ posCheckout }, true);
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(errors, ['Payment methods could not load']);
});
