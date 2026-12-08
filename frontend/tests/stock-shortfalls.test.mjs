import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  getStockShortfalls,
  newFrappeDoc,
  stubFrappe,
} from './helpers/frappe.mjs';
import { loadFrappeModels } from './helpers/models.mjs';

await loadFrappeModels();

test('the server tells a sale its stock shortfalls as edited, in one request', async () => {
  const shortfall = { item_code: 'Pen', shortfall: 1, message: 'Short' };
  const requests = stubFrappe(() => ({ data: [shortfall] }));
  const sale = newFrappeDoc('SalesInvoice', {
    items: [{ item_code: 'Pen', qty: 3 }],
  });

  assert.deepEqual(await getStockShortfalls(sale), [shortfall]);
  assert.equal(requests.length, 1);
  assert.equal(requests[0].path, '/api/v2/method/run_doc_method');
  assert.equal(requests[0].body.method, 'get_stock_shortfalls');
  assert.deepEqual(
    requests[0].body.document.items.map(({ item_code, qty }) => [
      item_code,
      qty,
    ]),
    [['Pen', 3]]
  );
});
