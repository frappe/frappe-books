import assert from 'node:assert/strict';
import { test } from 'node:test';
import { POS, posItemSearch, stubFrappe } from './helpers/frappe.mjs';

const riceRow = {
  name: 'Basmati Rice',
  barcodes: [{ barcode: '12345' }, { barcode: '890000000001' }],
  stock_uom: 'Kg',
  standard_rate: 80,
  is_stock_item: 1,
};
// What the server finds for each code.
const scans = {
  890000000001: { item_code: 'Basmati Rice', qty: 1, is_stock_quantity: 0 },
  211234501500: { item_code: 'Basmati Rice', qty: 1.5, is_stock_quantity: 1 },
};

/** Answers a scan as the server would, and the item's lookup with its row. */
function stubScans(onScan = () => {}) {
  return stubFrappe(({ path, body }) => {
    if (path.endsWith('.scan_barcode')) {
      onScan();
      return { message: scans[body.code] ?? {} };
    }
    return { message: [riceRow] };
  });
}

test('a scan asks the server what the code names, then loads that item', async () => {
  const requests = stubScans();
  const stock = { 'Basmati Rice': { availableQty: 4 } };
  const scanned = await posItemSearch.getScannedItem('211234501500 ', stock);
  const { item, quantity, isStockQuantity } = scanned;
  assert.deepEqual(
    [item.name, item.rate.float, item.trackItem, item.availableQty],
    ['Basmati Rice', 80, true, 4]
  );
  assert.deepEqual([quantity, isStockQuantity], [1.5, true]);

  assert.deepEqual(
    requests.map(({ path }) => path),
    [
      '/api/method/frappe_books.inventory.barcodes.scan_barcode',
      '/api/method/frappe.client.get_list',
    ]
  );
  assert.deepEqual(requests[0].body, { code: '211234501500' });
  assert.deepEqual(requests[1].body.filters, [['name', '=', 'Basmati Rice']]);
});

test('a code no item has looks up no item', async () => {
  const requests = stubScans();
  assert.equal(await posItemSearch.getScannedItem('Egg'), undefined);
  assert.equal(requests.length, 1);
});

test('a blank code looks nothing up', async () => {
  const requests = stubScans();
  assert.equal(await posItemSearch.getScannedItem('  '), undefined);
  assert.equal(requests.length, 0);
});

test('a POS scan adds an item the POS does not list, a weight in the stock unit', async () => {
  stubScans();
  const added = [];
  const pos = makeSearchPage();
  pos.addItem = async (item, quantity, addition) =>
    added.push([item.name, quantity, addition]);

  await pos.handleItemSearch('890000000001', true);
  await pos.handleItemSearch('211234501500', true);

  assert.deepEqual(added, [
    ['Basmati Rice', 1, { isStockQuantity: false }],
    ['Basmati Rice', 1.5, { isStockQuantity: true }],
  ]);
  assert.equal(pos.itemSearchTerm, '');
});

test('a POS scan keeps the text typed while its item was added', async () => {
  stubScans();
  const pos = makeSearchPage();
  // Cleared and typed the same code again.
  pos.addItem = async () => {
    await pos.handleItemSearch('');
    await pos.handleItemSearch('890000000001');
  };

  await pos.handleItemSearch('890000000001', true);
  assert.equal(pos.itemSearchTerm, '890000000001');
});

test('a POS scan clears its code when the input repeats it on change', async () => {
  stubScans();
  const pos = makeSearchPage();
  pos.addItem = () => pos.handleItemSearch('890000000001');

  await pos.handleItemSearch('890000000001', true);
  assert.equal(pos.itemSearchTerm, '');
});

test('a scan for a sale left during its lookup adds nothing and clears its code', async () => {
  const pos = makeSearchPage();
  const added = [];
  pos.addItem = async (item) => added.push(item.name);
  stubScans(() => {
    pos.sinvDoc = { name: 'SINV-HELD' };
  });

  await pos.handleItemSearch('890000000001', true);
  assert.deepEqual(added, []);
  assert.equal(pos.itemSearchTerm, '');
});

/** The POS page's search, on a new sale, with an empty catalog. */
function makeSearchPage() {
  return {
    ...POS.methods,
    items: [],
    itemQtyMap: {},
    itemSearchTerm: '',
    searchEdits: 0,
    sinvDoc: { name: 'new-sale' },
  };
}
