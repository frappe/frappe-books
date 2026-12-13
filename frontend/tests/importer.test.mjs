import assert from 'node:assert/strict';
import { test } from 'node:test';
import { parseCSV } from './helpers/accounting.mjs';
import { loadFrappeModels } from './helpers/frappeModels.mjs';
import {
  frappeModels,
  fyo,
  getCsvExportData,
  getExportFields,
  getExportTableFields,
  getGridRows,
  foldCase,
  Importer,
  stubFrappe,
} from './helpers/frappe.mjs';

await loadFrappeModels(frappeModels);

test('import columns report duplicates and missing required fields', async () => {
  const importer = new Importer('Customer', fyo);
  const required = [...importer.templateFieldsMap.values()].filter(
    (field) => field.required
  );
  assert.ok(required.length > 0);

  importer.assignedTemplateFields = [
    required[0].fieldKey,
    required[0].fieldKey,
    'Customer.unknown',
    'Customer.unknown',
  ];

  assert.deepEqual(importer.getDuplicateColumns(), [required[0].label]);
  assert.deepEqual(
    importer.getMissingRequiredColumns(),
    required.slice(1).map((field) => field.label)
  );
});

test('a required field the server has a default for is not required in a file', () => {
  const series = new Importer('NumberSeries', fyo);
  const start = series.templateFieldsMap.get('NumberSeries.start');
  assert.equal(start.required, false);

  const invoice = new Importer('SalesInvoice', fyo);
  const date = invoice.templateFieldsMap.get('SalesInvoice.posting_date');
  assert.equal(date.required, false);
});

test('child table fields are never required in an import template', async () => {
  const importer = new Importer('SalesInvoice', fyo);
  const childFields = [...importer.templateFieldsMap.values()].filter(
    (field) => field.parentSchemaChildField
  );

  assert.ok(childFields.some((field) => field.fieldname === 'item_code'));
  assert.ok(childFields.every((field) => !field.required));
});

test('a template starts with the name that groups each document’s rows', () => {
  const fields = (schemaName) => [
    ...new Importer(schemaName, fyo).templateFieldsMap.values(),
  ];
  const [invoiceNo] = fields('SalesInvoice');
  const accountKeys = fields('Account').map(({ fieldKey }) => fieldKey);

  assert.deepEqual(
    [invoiceNo.fieldKey, invoiceNo.label, invoiceNo.required],
    ['SalesInvoice.name', 'Invoice No', true]
  );
  assert.ok(accountKeys.includes('Account.account_name'));
  assert.ok(!accountKeys.includes('Account.name'));
});

test('a customer template holds a tax ID, not Indian GST fields', () => {
  const labels = [
    ...new Importer('Customer', fyo).templateFieldsMap.values(),
  ].map(({ label }) => label);

  assert.ok(labels.includes('Tax ID'));
  assert.ok(!labels.includes('GST Category'));
  assert.ok(!labels.includes('GSTIN / UIN'));
});

test('an invoice template holds HSN/SAC only for an Indian company', () => {
  const headers = () =>
    parseCSV(new Importer('SalesInvoice', fyo).getCSVTemplate())[0];
  fyo.singles.AccountingSettings = { country: 'India' };
  assert.ok(headers().includes('HSN/SAC (Items)'));
  fyo.singles.AccountingSettings = { country: 'United States' };
  assert.ok(!headers().includes('HSN/SAC (Items)'));
});

test('a non-Indian company can still pick HSN/SAC, for a file that holds it', () => {
  fyo.singles.AccountingSettings = { country: 'United States' };
  const importer = new Importer('SalesInvoice', fyo);
  const key = [...importer.templateFieldsMap.keys()].find((k) =>
    k.endsWith('.gst_hsn_code')
  );
  assert.equal(importer.templateFieldsPicked.get(key), false);

  importer.pickColumn(key, true);
  assert.ok(parseCSV(importer.getCSVTemplate())[0].includes('HSN/SAC (Items)'));
});

test("a non-Indian company's file maps its HSN/SAC column", () => {
  fyo.singles.AccountingSettings = { country: 'United States' };
  const importer = new Importer('SalesInvoice', fyo);
  const headers = parseCSV(importer.getCSVTemplate())[0];
  importer.selectFile(`${[...headers, 'HSN/SAC (Items)'].join(',')}\n`);

  const key = importer.assignedTemplateFields.at(-1);
  assert.ok(key?.endsWith('.gst_hsn_code'));
  assert.equal(importer.templateFieldsPicked.get(key), true);

  // The next file has no such column, so its template leaves HSN/SAC out again.
  importer.selectFile(`${headers.join(',')}\n`);
  assert.equal(importer.templateFieldsPicked.get(key), false);
  assert.ok(
    !parseCSV(importer.getCSVTemplate())[0].includes('HSN/SAC (Items)')
  );
});

test("a file's HSN/SAC column does not pick it back once the user left it out", () => {
  fyo.singles.AccountingSettings = { country: 'United States' };
  const importer = new Importer('SalesInvoice', fyo);
  const headers = parseCSV(importer.getCSVTemplate())[0];
  const key = [...importer.templateFieldsMap.keys()].find((k) =>
    k.endsWith('.gst_hsn_code')
  );
  importer.pickColumn(key, false);
  importer.selectFile(`${[...headers, 'HSN/SAC (Items)'].join(',')}\n`);

  assert.equal(importer.assignedTemplateFields.at(-1), null);
  assert.equal(importer.templateFieldsPicked.get(key), false);
});

test("a non-Indian company's export offers HSN/SAC, left out by default", () => {
  fyo.singles.AccountingSettings = { country: 'United States' };
  const field = getExportFields('Item').find(
    (f) => f.fieldname === 'gst_hsn_code'
  );
  assert.equal(field?.export, false);
});

test('an invoice template keeps Books’ column order, without the stock quantity the server sets', () => {
  const importer = new Importer('SalesInvoice', fyo);
  const headers = parseCSV(importer.getCSVTemplate())[0];

  assert.deepEqual(headers.slice(0, 12), [
    'Invoice No',
    'Number Series',
    'Customer',
    'Debit To',
    'Date',
    'Price List',
    'Sales Taxes and Charges Template',
    'Apply Discount After Tax',
    'Make Payment On Submit',
    'Make Delivery Note On Submit',
    'Notes',
    'Return Against',
  ]);
  assert.ok(headers.includes('Quantity (Items)'));
  assert.ok(!headers.includes('Qty as per Stock UOM (Items)'));
});

test('each table’s columns start with its row ID, which is not imported', () => {
  const importer = new Importer('SalesInvoice', fyo);
  const headers = parseCSV(importer.getCSVTemplate())[0];
  const items = headers.filter((header) => header.endsWith('(Items)'));

  assert.deepEqual(items.slice(0, 2), ['ID (Items)', 'Item (Items)']);
  assert.ok(headers.includes('ID (Sales Taxes and Charges)'));

  importer.assignedTemplateFields = [
    'SalesInvoice.name',
    'SalesInvoiceItem.name',
    'SalesInvoiceItem.item_code',
  ];
  importer.valueMatrix = [[{ value: 'A' }, { value: 'R-1' }, { value: 'Pen' }]];
  assert.deepEqual(parseCSV(importer.getImportFile().csv), [
    ['docstatus', 'items.item_code'],
    ['0', 'Pen'],
  ]);
});

test('a row without the name that groups it is a cell error, as the import would leave it out', () => {
  const importer = new Importer('SalesInvoice', fyo);
  importer.assignedTemplateFields = [
    'SalesInvoice.name',
    'SalesInvoice.customer',
  ];
  importer.valueMatrix = [
    [{ value: 'A' }, { value: 'Acme' }],
    [{ value: null }, { value: 'Acme' }],
  ];

  assert.deepEqual(importer.checkCellErrors(), ['(Row 2, Invoice No)']);
});

test('a list export’s CSV maps onto the template by its keys', async () => {
  const pick = (fields, fieldnames) =>
    fields.filter(({ fieldname }) => fieldnames.includes(fieldname));
  const [items] = getExportTableFields('SalesInvoice');
  stubFrappe(() => ({
    message: [
      {
        name: 'SINV-1',
        naming_series: 'SINV-',
        items: [{ item_code: 'Pen', qty: 2 }],
      },
    ],
  }));
  const csv = await getCsvExportData({
    schemaName: 'SalesInvoice',
    fields: pick(getExportFields('SalesInvoice'), [
      'name',
      'naming_series',
      'items',
    ]),
    tableFields: [
      { ...items, fields: pick(items.fields, ['item_code', 'qty']) },
    ],
    limit: null,
    filters: [],
  });
  const importer = new Importer('SalesInvoice', fyo);

  importer.selectFile(csv);

  assert.deepEqual(importer.assignedTemplateFields.slice(0, 4), [
    'SalesInvoice.name',
    'SalesInvoice.naming_series',
    'SalesInvoiceItem.item_code',
    'SalesInvoiceItem.qty',
  ]);
  assert.deepEqual(
    importer.valueMatrix.map((row) => row.map(({ value }) => value)),
    [['SINV-1', 'SINV-', 'Pen', 2]]
  );
});

test('a file with fewer columns than the template has only its own columns', () => {
  const importer = new Importer('Customer', fyo);
  const [first, , third] = importer.assignedTemplateFields;

  importer.selectFile([`${third},${first}`, 'a,b'].join('\n'));

  assert.deepEqual(importer.assignedTemplateFields, [third, first]);
  assert.deepEqual(importer.getDuplicateColumns(), []);

  const headless = new Importer('Customer', fyo);
  headless.selectFile('a,b');
  assert.deepEqual(headless.assignedTemplateFields, [null, null]);
});

test('a header row with a column of the file’s own maps the columns it names', () => {
  const importer = new Importer('Customer', fyo);
  const [first, second] = importer.assignedTemplateFields;
  const header = (key) => importer.templateHeadersByFieldKey.get(key);

  importer.selectFile(
    [`${header(first)},${header(second)},Comments`, 'a,b,c'].join('\n')
  );

  assert.deepEqual(importer.assignedTemplateFields, [first, second, null]);
  assert.equal(importer.valueMatrix.length, 1);
});

test("a new file replaces the rows, keeping the user's column picks", () => {
  fyo.singles.AccountingSettings = { country: 'United States' };
  const importer = new Importer('Item', fyo);
  const header = (fieldname) =>
    importer.templateHeadersByFieldKey.get(`Item.${fieldname}`);
  importer.pickColumn('Item.description', false);
  importer.selectFile(
    [`${header('item_name')},${header('gst_hsn_code')}`, 'Pen,3304'].join('\n')
  );

  importer.selectFile(
    [`${header('item_name')},${header('description')}`, 'Ink,Blue'].join('\n')
  );

  assert.deepEqual(importer.assignedTemplateFields, ['Item.item_name', null]);
  assert.deepEqual(
    importer.valueMatrix.map(([cell]) => cell.value),
    ['Ink']
  );
});

test('an unreadable file leaves the last file in place', () => {
  fyo.singles.AccountingSettings = { country: 'United States' };
  const importer = new Importer('Item', fyo);
  const header = (fieldname) =>
    importer.templateHeadersByFieldKey.get(`Item.${fieldname}`);
  importer.selectFile(
    [`${header('item_name')},${header('gst_hsn_code')}`, 'Pen,3304'].join('\n')
  );

  assert.throws(
    () => importer.selectFile([header('item_name'), '"Ink'].join('\n')),
    /quote that is never closed/
  );
  assert.deepEqual(importer.assignedTemplateFields, [
    'Item.item_name',
    'Item.gst_hsn_code',
  ]);
  assert.deepEqual(
    importer.valueMatrix.map(([cell]) => cell.value),
    ['Pen']
  );
});

test('a data row that names a field is a record, not the header', () => {
  const importer = new Importer('Customer', fyo);

  importer.selectFile(['Customer Name', 'Acme', 'Tax ID', 'Beta'].join('\n'));

  assert.deepEqual(importer.assignedTemplateFields, ['Customer.customer_name']);
  assert.deepEqual(
    importer.valueMatrix.map(([cell]) => cell.value),
    ['Acme', 'Tax ID', 'Beta']
  );
});

test('leaving a column out moves the later picked columns up', async () => {
  const importer = new Importer('Customer', fyo);
  const [first, second, third] = importer.assignedTemplateFields;

  importer.pickColumn(first, false);

  assert.deepEqual(importer.assignedTemplateFields.slice(0, 2), [
    second,
    third,
  ]);
  // The grid is as wide as the picked fields.
  assert.equal(
    importer.assignedTemplateFields.length,
    importer.numColumnsPicked
  );
  assert.equal(importer.templateFieldsPicked.get(first), false);
});

test('picking a field adds an empty column to a grid without a file; leaving one out frees its column', () => {
  const importer = new Importer('Item', fyo);
  importer.pickColumn('Item.description', false);
  const width = importer.assignedTemplateFields.length;
  importer.addRow();

  importer.pickColumn('Item.description', true);

  assert.equal(importer.assignedTemplateFields.at(-1), 'Item.description');
  assert.equal(importer.valueMatrix[0].length, width + 1);

  importer.pickColumn('Item.item_name', false);

  assert.equal(importer.assignedTemplateFields.length, width + 1);
  assert.ok(!importer.assignedTemplateFields.includes('Item.item_name'));
});

test('fix failed keeps a file’s columns, which picking a field leaves as they are', () => {
  const importer = new Importer('Customer', fyo);
  const [first, second, third] = importer.assignedTemplateFields;
  importer.selectFile([`${first},${second}`, 'a,b', 'c,d'].join('\n'));

  importer.keepRows([1]);
  importer.pickColumn(third, false);
  importer.pickColumn(third, true);

  assert.deepEqual(importer.assignedTemplateFields, [first, second]);
  assert.deepEqual(
    importer.valueMatrix.map((row) => row.length),
    [2]
  );
});

function importRows(importer) {
  return parseCSV(importer.getImportFile().csv);
}

test('the import file puts each document’s rows together, its values on the first', async () => {
  const importer = new Importer('SalesInvoice', fyo);
  importer.assignedTemplateFields = [
    'SalesInvoice.name',
    'SalesInvoice.customer',
    'SalesInvoiceItem.item_code',
    'SalesInvoiceItem.qty',
  ];
  importer.valueMatrix = [
    [{ value: 'A' }, { value: 'Ann' }, { value: 'Pen' }, { value: 2 }],
    [{ value: 'B' }, { value: 'Bob' }, { value: 'Ink' }, { value: 1 }],
    [{ value: 'A' }, { value: 'Amy' }, { value: 'Pad' }, { value: 3 }],
    [{ value: null }, { value: 'Cid' }, { value: 'Pen' }, { value: 1 }],
  ];

  const file = importer.getImportFile();
  // Frappe names numbered documents, so their name only groups the rows.
  assert.deepEqual(parseCSV(file.csv), [
    ['docstatus', 'customer', 'items.item_code', 'items.qty'],
    ['0', 'Amy', 'Pen', '2'],
    ['', '', 'Pad', '3'],
    ['0', 'Bob', 'Ink', '1'],
  ]);
  assert.deepEqual(file.gridRows, [0, 2, 1]);
  assert.deepEqual(getGridRows(file, [2, 3]), [0, 2]);
  assert.equal(importer.getRowName(2), 'A');
});

test('a failed row without a name is named by its row number', () => {
  const importer = new Importer('Address', fyo);
  importer.assignedTemplateFields = ['Address.address_line1'];
  importer.valueMatrix = [[{ value: '1 Road' }], [{ value: '2 Road' }]];

  assert.equal(importer.getRowName(1), 'Row 2');
});

test('a template without a name column imports a document per row, as Frappe names addresses', () => {
  const importer = new Importer('Address', fyo);
  importer.assignedTemplateFields = [
    'Address.address_title',
    'Address.address_line1',
  ];
  importer.valueMatrix = [
    [{ value: 'Home' }, { value: '1 Road' }],
    [{ value: 'Shop' }, { value: '2 Road' }],
  ];

  assert.equal(importer.getNameIndex(), -1);
  assert.deepEqual(importRows(importer), [
    ['docstatus', 'address_title', 'address_line1'],
    ['0', 'Home', '1 Road'],
    ['0', 'Shop', '2 Road'],
  ]);
});

test('named documents import their name under the DocType’s fieldname', async () => {
  const lead = new Importer('Lead', fyo);
  lead.assignedTemplateFields = ['Lead.lead_name', 'Lead.email_id'];
  lead.valueMatrix = [[{ value: 'Ann' }, { value: 'ann@example.com' }]];
  assert.deepEqual(importRows(lead), [
    ['docstatus', 'lead_name', 'email_id'],
    ['0', 'Ann', 'ann@example.com'],
  ]);

  const account = new Importer('Account', fyo);
  account.assignedTemplateFields = [
    'Account.account_name',
    'Account.parent_account',
  ];
  account.valueMatrix = [[{ value: 'Petty Cash' }, { value: 'Cash' }]];
  assert.deepEqual(importRows(account), [
    ['docstatus', 'account_name', 'parent_account'],
    ['0', 'Petty Cash', 'Cash'],
  ]);
  // A doctype named by a field groups its rows by that field.
  assert.equal(account.getRowName(0), 'Petty Cash');
});

test('import cells are written as Frappe’s Data Import parses them', async () => {
  const importer = new Importer('SalesInvoice', fyo);
  importer.assignedTemplateFields = [
    'SalesInvoice.name',
    'SalesInvoice.posting_date',
    'SalesInvoice.discount_after_tax',
    'SalesInvoiceItem.price_list_rate',
  ];
  importer.valueMatrix = [
    [
      { value: 'A' },
      { value: new Date(Date.UTC(2026, 8, 30, 4, 35)) },
      { value: true },
      { value: fyo.pesa(12.5) },
    ],
  ];

  assert.deepEqual(importRows(importer)[1], ['0', '2026-09-30', '1', '12.5']);

  // A payment posted on a date and time before; a shift still opens at one.
  const shift = new Importer('POSOpeningEntry', fyo);
  shift.assignedTemplateFields = [
    'POSOpeningEntry.name',
    'POSOpeningEntry.period_start_date',
  ];
  shift.valueMatrix = [
    [{ value: 'A' }, { value: new Date(Date.UTC(2026, 8, 30, 4, 35)) }],
  ];
  assert.deepEqual(importRows(shift)[1], ['0', '2026-09-30 10:05:00.000']);
});

test('import datetimes are read as system time, whatever the browser’s time zone', async () => {
  // The system time zone is Asia/Kolkata; the browser is in Tokyo.
  process.env.TZ = 'Asia/Tokyo';
  const importer = new Importer('POSOpeningEntry', fyo);
  importer.selectFile(
    [
      'POSOpeningEntry.name,POSOpeningEntry.period_start_date',
      'A,2026-01-01',
      'B,2026-01-01 10:00:00',
      'C,2026-01-01T10:00:00+05:30',
    ].join('\n')
  );
  // Hash-named, so no template field names the rows; the file groups them by name.
  importer.assignedTemplateFields[0] = 'POSOpeningEntry.name';
  for (const [name] of importer.valueMatrix) {
    name.value = name.rawValue;
  }

  assert.deepEqual(
    importer.valueMatrix.map(([, date]) => date.error ?? false),
    [false, false, false]
  );
  assert.deepEqual(
    importRows(importer)
      .slice(1)
      .map(([, date]) => date),
    [
      '2026-01-01 00:00:00.000',
      '2026-01-01 10:00:00.000',
      '2026-01-01 10:00:00.000',
    ]
  );
  delete process.env.TZ;
});

test('fix failed keeps the failed rows and the file columns', async () => {
  const importer = new Importer('Customer', fyo);
  importer.assignedTemplateFields = [
    'Customer.email_id',
    'Customer.customer_name',
  ];
  importer.valueMatrix = [
    [{ value: 'a@example.com' }, { value: 'A' }],
    [{ value: 'b@example.com' }, { value: 'B' }],
    [{ value: 'c@example.com' }, { value: 'C' }],
  ];

  importer.keepRows([1, 2]);

  assert.deepEqual(
    importer.valueMatrix.map((row) => row[1].value),
    ['B', 'C']
  );
  assert.deepEqual(importer.assignedTemplateFields, [
    'Customer.email_id',
    'Customer.customer_name',
  ]);
});

test('a Check cell reads 1/0, Yes/No and True/False; other text is a cell error', () => {
  const importer = new Importer('Account', fyo);
  const column = importer.assignedTemplateFields.indexOf('Account.is_group');
  assert.notEqual(column, -1);
  const read = (text) => importer.getValueMatrixItem(column, text);

  for (const text of ['1', 'Yes', 'TRUE', ' true ']) {
    assert.deepEqual(read(text), { value: true, rawValue: text }, text);
  }
  for (const text of ['0', 'No', 'false']) {
    assert.deepEqual(read(text), { value: false, rawValue: text }, text);
  }
  assert.equal(read('maybe').error, true);
});

test('a grid edit stays, as text, when its column gets another field', () => {
  const importer = new Importer('Item', fyo);
  importer.selectFile(
    [
      'Item.item_code,Item.is_stock_item,UOMConversionDetail.conversion_factor',
      'Pen,1,10',
    ].join('\n')
  );
  const cells = () =>
    importer.valueMatrix[0].map(({ value, error }) => [value, !!error]);
  importer.setCell(0, 0, 'Ink');
  importer.setCell(0, 1, false);
  importer.setCell(0, 2, 0);

  importer.setTemplateField(0, 'Item.item_name');
  importer.setTemplateField(1, 'Item.batch_number_series');
  importer.setTemplateField(2, 'Item.description');
  assert.deepEqual(cells(), [
    ['Ink', false],
    ['0', false],
    ['0', false],
  ]);

  importer.setTemplateField(1, 'Item.is_stock_item');
  importer.setTemplateField(2, 'UOMConversionDetail.conversion_factor');
  assert.deepEqual(cells().slice(1), [
    [false, false],
    [0, false],
  ]);

  // A cleared cell is an edit too.
  importer.setCell(0, 0, '');
  importer.setTemplateField(0, 'Item.has_batch_no');
  assert.deepEqual(importer.valueMatrix[0][0], {
    value: null,
    rawValue: 'Pen',
    editedText: '',
  });
});

test('a short file row gets empty cells, which a column’s new field reads', () => {
  const importer = new Importer('Item', fyo);
  importer.selectFile(
    [
      'Item.item_code,Item.item_name,Item.is_stock_item',
      'Pen,Blue pen,1',
      'Ink',
    ].join('\n')
  );
  assert.deepEqual(
    importer.valueMatrix.map((row) => row.length),
    [3, 3]
  );

  importer.setTemplateField(2, 'Item.has_batch_no');

  assert.deepEqual(
    importer.valueMatrix.map((row) => [row[2].value, !!row[2].error]),
    [
      [true, false],
      [null, false],
    ]
  );
});

test('an added row’s Check cell stays valid when its column gets the field again', () => {
  const importer = new Importer('Item', fyo);
  importer.addRow();
  const column = importer.assignedTemplateFields.indexOf('Item.is_stock_item');

  importer.setTemplateField(column, 'Item.is_stock_item');

  assert.equal(importer.valueMatrix[0][column].error, undefined);
});

test('a header matches its field whatever its case, as an older label did', () => {
  const importer = new Importer('Customer', fyo);
  importer.selectFile('Customer Name,Email Id\nAda,ada@example.com\n');
  assert.deepEqual(
    importer.assignedTemplateFields.map((key) => key?.split('.')[1]),
    ['customer_name', 'email_id']
  );
});

test('a value spelled like a field key in another case is a value, not a header', () => {
  const importer = new Importer('Customer', fyo);
  importer.selectFile(
    'Customer Name,Email Id\nCustomer.CUSTOMERNAME,ada@example.com\n'
  );
  assert.equal(importer.valueMatrix.length, 1);
  assert.equal(importer.assignedTemplateFields[1], 'Customer.email_id');
});

test('a header in another case names its field, unless it could name two', () => {
  const folded = foldCase(
    new Map([
      ['Email ID', 'Customer.email_id'],
      ['Tax ID', 'Customer.tax_id'],
      ['Tax Id', 'Customer.custom_tax_id'],
    ])
  );
  assert.deepEqual([...folded], [['email id', 'Customer.email_id']]);
});
