import assert from 'node:assert/strict';
import { test } from 'node:test';
import { getBooksMeta } from './helpers/doctypes.mjs';
import {
  frappeModels,
  fyo,
  getSchema,
  loadFrappeDocTypes,
  loadSaved,
  newFrappeDoc,
  registerFrappeModels,
  stubFrappe,
} from './helpers/frappe.mjs';

stubFrappe(({ path, body }) =>
  path.endsWith('get_books_meta')
    ? { message: getBooksMeta(body.doctypes) }
    : { data: [] }
);
registerFrappeModels({ Item: frappeModels.Item });
await loadFrappeDocTypes();

const hidden = (doc, fieldname) =>
  doc.getFieldState(doc.fieldMap[fieldname]).hidden;

test('the Item form shows the fields, labels, placeholders and sections it showed', () => {
  const layout = getSchema('Item')
    .fields.filter((field) => !field.meta)
    .map(({ fieldname, label, placeholder, section }) =>
      [fieldname, label, placeholder, section].join(' | ')
    );
  assert.deepEqual(layout, [
    'image | Image |  | Default',
    'item_code | Item Code |  | Default',
    'item_name | Item Name |  | Default',
    'item_group | Item Group | Item Group | Default',
    'item_type | Type | Type | Default',
    'stock_uom | Default Unit of Measure | Default Unit of Measure | Details',
    'standard_rate | Rate |  | Details',
    'description | Description | Item Description | Details',
    'item_defaults | Item Defaults |  | Accounting',
    'income_account | Income Account |  | Accounting',
    'expense_account | Expense Account |  | Accounting',
    'taxes | Taxes |  | Taxes',
    'gst_hsn_code | HSN/SAC | HSN/SAC Code | Taxes',
    'is_stock_item | Maintain Stock |  | Inventory',
    'default_warehouse | Default Warehouse |  | Inventory',
    'has_batch_no | Has Batch No |  | Inventory',
    'create_new_batch | Automatically Create New Batch |  | Inventory',
    'batch_number_series | Batch Number Series |  | Inventory',
    'has_serial_no | Has Serial No |  | Inventory',
    'serial_no_series | Serial Number Series |  | Inventory',
    'uoms | UOM Conversions |  | UOM Conversions',
    'barcodes | Barcodes |  | Barcodes',
  ]);
  assert.deepEqual(getSchema('UOMConversionDetail').tableFields, [
    'uom',
    'conversion_factor',
  ]);
});

test('the item quick form asks for the item code first', () => {
  assert.equal(getSchema('Item').quickEditFields[0], 'item_code');
});

test('item fields hide by the item and by the features turned on', async () => {
  fyo.singles.AccountingSettings = { enable_inventory: true };
  fyo.singles.InventorySettings = { enable_serial_number: true };
  const item = newFrappeDoc('Item', { item_code: 'Tea' });

  assert.equal(hidden(item, 'is_stock_item'), false);
  assert.equal(hidden(item, 'has_serial_no'), true);
  assert.equal(hidden(item, 'barcodes'), true);
  assert.equal(hidden(item, 'has_batch_no'), true);
  assert.equal(hidden(item, 'item_group'), true);
  await item.set('is_stock_item', true);
  assert.equal(hidden(item, 'has_serial_no'), false);
  assert.equal(hidden(item, 'serial_no_series'), true);
  await item.set('has_serial_no', true);
  assert.equal(hidden(item, 'serial_no_series'), false);

  await item.set('item_type', 'Service');
  assert.equal(hidden(item, 'is_stock_item'), true);
  fyo.singles.AccountingSettings = {};
  await item.set('item_type', 'Product');
  // A set field stays, to clear what the server refuses while its feature is off.
  assert.equal(hidden(item, 'is_stock_item'), false);
  await item.set('is_stock_item', false);
  assert.equal(hidden(item, 'is_stock_item'), true);
});

test('Has Batch shows only for items that track inventory', async () => {
  fyo.singles.AccountingSettings = { enable_inventory: true };
  fyo.singles.InventorySettings = { enable_batches: true };
  const item = newFrappeDoc('Item', { item_code: 'Chai' });

  assert.equal(hidden(item, 'has_batch_no'), true);
  await item.set('is_stock_item', true);
  assert.equal(hidden(item, 'has_batch_no'), false);
});

test('a saved item keeps its set-once fields and hides tracking it did not use', async () => {
  fyo.singles.AccountingSettings = { enable_inventory: true };
  const item = newFrappeDoc('Item', {
    name: 'Kettle',
    item_code: 'Kettle',
    is_stock_item: false,
  });
  await loadSaved(item);
  for (const fieldname of [
    'stock_uom',
    'item_type',
    'is_stock_item',
    'has_batch_no',
  ]) {
    assert.equal(item.getFieldState(item.fieldMap[fieldname]).readOnly, true);
  }
  assert.equal(item.getFieldState(item.fieldMap.standard_rate).readOnly, false);
  assert.equal(hidden(item, 'is_stock_item'), true);
});

test('the item form shows bad values at their fields, as the server refuses them', async () => {
  fyo.singles.AccountingSettings = { country: 'India' };
  const item = newFrappeDoc('Item', { item_code: 'Mug' });
  await assert.rejects(item.set('standard_rate', fyo.pesa(-1)), {
    name: 'ValidationError',
    message: 'Value cannot be negative for Books Item: Rate',
  });
});

test('HSN/SAC shows only for an Indian company, and keeps a bad code for the server to refuse', async () => {
  fyo.singles.AccountingSettings = { country: 'United States' };
  const item = newFrappeDoc('Item', { item_code: 'Kettle' });

  assert.equal(hidden(item, 'gst_hsn_code'), true);
  fyo.singles.AccountingSettings = { country: 'India' };
  assert.equal(hidden(item, 'gst_hsn_code'), false);
  await item.set('gst_hsn_code', '123');
  assert.equal(item.gst_hsn_code, '123');
});

test('item links filter and create items by Frappe fieldnames', async () => {
  const SalesInvoiceItem = frappeModels.SalesInvoice.rowModels.items;
  const StockEntryDetail = frappeModels.StockEntry.rowModels.items;
  assert.equal(SalesInvoiceItem.filters.item_code, undefined);
  assert.equal(SalesInvoiceItem.createFilters.item_code, undefined);
  assert.deepEqual(StockEntryDetail.filters.item_code(), [
    ['is_stock_item', '=', 1],
  ]);
  assert.deepEqual(StockEntryDetail.createFilters.item_code(), [
    ['is_stock_item', '=', 1],
    ['item_type', '=', 'Product'],
  ]);
});

test('item default accounts filter by the item tracking, as the server checks them', async () => {
  fyo.singles.AccountingSettings = {};
  const item = newFrappeDoc('Item', { item_code: 'Kettle' });
  await item.append('item_defaults', {});
  const [row] = item.item_defaults;
  const { filters } = frappeModels.Item.rowModels.item_defaults;

  assert.deepEqual(filters.income_account(row), [
    ['is_group', '=', 0],
    ['root_type', '=', 'Income'],
  ]);
  assert.deepEqual(filters.expense_account(row)[1], [
    'root_type',
    '=',
    'Expense',
  ]);
  await item.set('is_stock_item', true);
  assert.deepEqual(filters.expense_account(row)[1], [
    'root_type',
    '=',
    'Liability',
  ]);
  assert.equal(hidden(row, 'default_warehouse'), true);
});

test('a saved item makes both sales and purchase invoices', () => {
  const labels = (notInserted) =>
    frappeModels.Item.getActions(fyo)
      .filter(({ condition }) => condition({ notInserted }))
      .map(({ label }) => label);
  assert.deepEqual(labels(false), ['Sales Invoice', 'Purchase Invoice']);
  assert.deepEqual(labels(true), []);
});

test('item defaults show as fields of the company row, made by a value and gone with the last', async () => {
  fyo.singles.AccountingSettings = { enable_inventory: true };
  const item = newFrappeDoc('Item', { item_code: 'Kettle' });
  assert.equal(item.income_account, null);

  await item.set('income_account', 'Sales');
  await item.set('default_warehouse', 'Stores');
  assert.equal(item.item_defaults.length, 1);
  assert.equal(item.item_defaults[0].income_account, 'Sales');
  assert.equal(item.item_defaults[0].default_warehouse, 'Stores');

  await item.set('income_account', null);
  assert.equal(item.item_defaults.length, 1);
  await item.set('default_warehouse', null);
  assert.deepEqual(item.item_defaults, []);
  // Files hold the table, not the fields.
  assert.equal(item.fieldMap.income_account.clientOnly, true);
});

test("accounts the server filled are refilled after an edit, and a user's are kept", async () => {
  const sent = [];
  stubFrappe(({ body }) => {
    sent.push(body.document);
    const { item_type = 'Product' } = body.document;
    const row = body.document.item_defaults?.[0] ?? {};
    const income = item_type === 'Product' ? 'Sales' : 'Service';
    return {
      docs: [
        {
          ...body.document,
          item_defaults: [
            {
              ...row,
              company: 'Books Co',
              income_account: row.income_account ?? income,
            },
          ],
        },
      ],
    };
  });
  const item = newFrappeDoc('Item', { item_code: 'Tea' });
  await item.preview();
  assert.equal(item.income_account, 'Sales');

  await item.set('item_type', 'Service');
  await item.whenFilled();
  assert.equal(sent.at(-1).item_defaults[0].income_account, undefined);
  assert.equal(item.income_account, 'Service');

  await item.set('income_account', 'Consulting');
  await item.set('item_type', 'Product');
  await item.whenFilled();
  assert.equal(item.income_account, 'Consulting');
});
