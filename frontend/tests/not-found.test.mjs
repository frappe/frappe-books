import assert from 'node:assert/strict';
import { test } from 'node:test';
import { getRoutePage, loadTestDocTypes } from './helpers/frappe.mjs';

await loadTestDocTypes();

test('a route that names no Books schema shows Not Found', () => {
  const page = {};
  const pageOf = (params) => getRoutePage({ params }, page);

  assert.equal(pageOf({ schemaName: 'Item' }), page);
  assert.equal(pageOf({}), page);
  assert.notEqual(pageOf({ schemaName: 'GeneralLedger' }), page);
});
