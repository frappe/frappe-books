import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  POS,
  hasUnsavedEdits,
  loadSaved,
  loadTestDocTypes,
  newFrappeDoc,
} from './helpers/frappe.mjs';

await loadTestDocTypes();

test('only edits not saved yet ask before the page unloads', async () => {
  const item = newFrappeDoc('Item', { name: 'Mocha' });
  assert.equal(hasUnsavedEdits(), false);

  await item.set('rate', 5);
  assert.equal(hasUnsavedEdits(), true);

  await loadSaved(item);
  assert.equal(hasUnsavedEdits(), false);
});

test('a POS sale left unsaved for the next one does not ask', async () => {
  const sale = newFrappeDoc('Item', { name: 'Cart' });
  await sale.set('rate', 5);

  POS.watch.sinvDoc(newFrappeDoc('Item'), sale);
  assert.equal(hasUnsavedEdits(), false);
});
