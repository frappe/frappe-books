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
  const importer = new Importer('Party', fyo);
  const required = [...importer.templateFieldsMap.values()].filter(
    (field) => field.required
  );
  assert.ok(required.length > 0);

  importer.assignedTemplateFields = [
    required[0].fieldKey,
    required[0].fieldKey,
    'Party.unknown',
    'Party.unknown',
  ];

  assert.deepEqual(importer.getDuplicateColumns(), [required[0].label]);
  assert.deepEqual(
    importer.getMissingRequiredColumns(),
    required.slice(1).map((field) => field.label)
  );
});

test('child table fields are never required in an import template', async () => {
  const importer = new Importer('SalesInvoice', fyo);
  const childFields = [...importer.templateFieldsMap.values()].filter(
    (field) => field.parentSchemaChildField
  );

  assert.ok(childFields.some((field) => field.fieldname === 'item'));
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

test('a party template holds a tax ID, not Indian GST fields', () => {
  const labels = [...new Importer('Party', fyo).templateFieldsMap.values()].map(
    ({ label }) => label
  );

  assert.ok(labels.includes('Tax ID'));
  assert.ok(!labels.includes('GST Registration'));
  assert.ok(!labels.includes('GSTIN No.'));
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
    k.endsWith('.hsn_code')
  );
  assert.equal(importer.templateFieldsPicked.get(key), false);

  importer.pickColumn(key, true);
  assert.ok(parseCSV(importer.getCSVTemplate())[0].includes('HSN/SAC (Items)'));
});

test('a field picked before a file is loaded gets a column in the grid', () => {
  fyo.singles.AccountingSettings = { country: 'United States' };
  const importer = new Importer('SalesInvoice', fyo);
  const key = [...importer.templateFieldsMap.keys()].find((k) =>
    k.endsWith('.hsn_code')
  );

  importer.pickColumn(key, true);
  importer.addRow();

  const column = importer.assignedTemplateFields.indexOf(key);
  assert.ok(column >= 0);
  assert.equal(
    importer.valueMatrix[0].length,
    importer.assignedTemplateFields.length
  );
});

test("a non-Indian company's file maps its HSN/SAC column", () => {
  fyo.singles.AccountingSettings = { country: 'United States' };
  const importer = new Importer('SalesInvoice', fyo);
  const headers = parseCSV(importer.getCSVTemplate())[0];
  importer.selectFile(`${[...headers, 'HSN/SAC (Items)'].join(',')}\n`);

  const key = importer.assignedTemplateFields.at(-1);
  assert.ok(key?.endsWith('.hsn_code'));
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
    k.endsWith('.hsn_code')
  );
  importer.pickColumn(key, false);
  importer.selectFile(`${[...headers, 'HSN/SAC (Items)'].join(',')}\n`);

  assert.equal(importer.assignedTemplateFields.at(-1), null);
  assert.equal(importer.templateFieldsPicked.get(key), false);
});

test("a non-Indian company's export offers HSN/SAC, left out by default", () => {
  fyo.singles.AccountingSettings = { country: 'United States' };
  const field = getExportFields('Item').find((f) => f.fieldname === 'hsn_code');
  assert.equal(field?.export, false);
});

test('an invoice template keeps Books’ column order, without the quantity the server sets', () => {
  const importer = new Importer('SalesInvoice', fyo);
  const headers = parseCSV(importer.getCSVTemplate())[0];

  assert.deepEqual(headers.slice(0, 12), [
    'Invoice No',
    'Number Series',
    'Customer',
    'Account',
    'Date',
    'Price List',
    'Apply Discount After Tax',
    'Make Payment On Submit',
    'Make Shipment On Submit',
    'Notes',
    'Back Reference',
    'Return Against',
  ]);
  assert.ok(headers.includes('Quantity (Items)'));
  assert.ok(!headers.includes('Qty (Items)'));
});

test('each table’s columns start with its row ID, which is not imported', () => {
  const importer = new Importer('SalesInvoice', fyo);
  const headers = parseCSV(importer.getCSVTemplate())[0];
  const items = headers.filter((header) => header.endsWith('(Items)'));

  assert.deepEqual(items.slice(0, 2), ['ID (Items)', 'Item (Items)']);
  assert.ok(headers.includes('ID (Coupons)'));

  importer.assignedTemplateFields = [
    'SalesInvoice.name',
    'SalesInvoiceItem.name',
    'SalesInvoiceItem.item',
  ];
  importer.valueMatrix = [[{ value: 'A' }, { value: 'R-1' }, { value: 'Pen' }]];
  assert.deepEqual(parseCSV(importer.getImportFile().csv), [
    ['docstatus', 'items.item'],
    ['0', 'Pen'],
  ]);
});

test('a list export’s CSV maps onto the template by its keys', async () => {
  const pick = (fields, fieldnames) =>
    fields.filter(({ fieldname }) => fieldnames.includes(fieldname));
  const [items] = getExportTableFields('SalesInvoice');
  stubFrappe(() => ({
    message: [
      {
        name: 'SINV-1',
        number_series: 'SINV-',
        items: [{ item: 'Pen', quantity: 2 }],
      },
    ],
  }));
  const csv = await getCsvExportData({
    schemaName: 'SalesInvoice',
    fields: pick(getExportFields('SalesInvoice'), [
      'name',
      'number_series',
      'items',
    ]),
    tableFields: [
      { ...items, fields: pick(items.fields, ['item', 'quantity']) },
    ],
    limit: null,
    filters: [],
  });
  const importer = new Importer('SalesInvoice', fyo);

  importer.selectFile(csv);

  assert.deepEqual(importer.assignedTemplateFields.slice(0, 4), [
    'SalesInvoice.name',
    'SalesInvoice.number_series',
    'SalesInvoiceItem.item',
    'SalesInvoiceItem.quantity',
  ]);
  assert.deepEqual(
    importer.valueMatrix.map((row) => row.map(({ value }) => value)),
    [['SINV-1', 'SINV-', 'Pen', 2]]
  );
});

test('a file with fewer columns than the template has only its own columns', () => {
  const importer = new Importer('Party', fyo);
  const [first, , third] = importer.assignedTemplateFields;

  importer.selectFile([`${third},${first}`, 'a,b'].join('\n'));

  assert.deepEqual(importer.assignedTemplateFields, [third, first]);
  assert.deepEqual(importer.getDuplicateColumns(), []);

  const headless = new Importer('Party', fyo);
  headless.selectFile('a,b');
  assert.deepEqual(headless.assignedTemplateFields, [null, null]);
});

test('a header row with a column of the file’s own maps the columns it names', () => {
  const importer = new Importer('Party', fyo);
  const [first, second] = importer.assignedTemplateFields;
  const header = (key) => importer.templateHeadersByFieldKey.get(key);

  importer.selectFile(
    [`${header(first)},${header(second)},Comments`, 'a,b,c'].join('\n')
  );

  assert.deepEqual(importer.assignedTemplateFields, [first, second, null]);
  assert.equal(importer.valueMatrix.length, 1);
});

test('a failed row without a name is named by its row number', () => {
  const importer = new Importer('Address', fyo);
  importer.assignedTemplateFields = ['Address.address_line1'];
  importer.valueMatrix = [[{ value: '1 Road' }], [{ value: '2 Road' }]];

  assert.equal(importer.getRowName(1), 'Row 2');
});

test('a required field the server has a default for is not required in a file', () => {
  const series = new Importer('NumberSeries', fyo);
  assert.equal(
    series.templateFieldsMap.get('NumberSeries.start').required,
    false
  );

  const invoice = new Importer('SalesInvoice', fyo);
  assert.equal(
    invoice.templateFieldsMap.get('SalesInvoice.date').required,
    false
  );
});

test('a data row that names a field is a record, not the header', () => {
  const importer = new Importer('Party', fyo);
  const [first, second] = importer.assignedTemplateFields;
  const header = (key) => importer.templateHeadersByFieldKey.get(key);

  importer.selectFile(
    [header(first), 'Acme', header(second), 'Beta'].join('\n')
  );

  assert.deepEqual(importer.assignedTemplateFields, [first]);
  assert.deepEqual(
    importer.valueMatrix.map(([cell]) => cell.value),
    ['Acme', header(second), 'Beta']
  );
});

test('leaving a column out moves the later picked columns up', async () => {
  const importer = new Importer('Party', fyo);
  const [first, second, third] = importer.assignedTemplateFields;

  importer.pickColumn(first, false);

  assert.deepEqual(importer.assignedTemplateFields.slice(0, 2), [
    second,
    third,
  ]);
  assert.equal(importer.assignedTemplateFields.at(-1), null);
  assert.equal(importer.templateFieldsPicked.get(first), false);
});

function importRows(importer) {
  return parseCSV(importer.getImportFile().csv);
}

test('the import file puts each document’s rows together, its values on the first', async () => {
  const importer = new Importer('SalesInvoice', fyo);
  importer.assignedTemplateFields = [
    'SalesInvoice.name',
    'SalesInvoice.party',
    'SalesInvoiceItem.item',
    'SalesInvoiceItem.quantity',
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
    ['docstatus', 'party', 'items.item', 'items.quantity'],
    ['0', 'Amy', 'Pen', '2'],
    ['', '', 'Pad', '3'],
    ['0', 'Bob', 'Ink', '1'],
  ]);
  assert.deepEqual(file.gridRows, [0, 2, 1]);
  assert.deepEqual(getGridRows(file, [2, 3]), [0, 2]);
  assert.equal(importer.getRowName(2), 'A');
});

test('named documents import their name under the DocType’s fieldname', async () => {
  const party = new Importer('Party', fyo);
  party.assignedTemplateFields = ['Party.name', 'Party.default_account'];
  party.valueMatrix = [[{ value: 'Ann' }, { value: 'Debtors' }]];
  assert.deepEqual(importRows(party), [
    ['docstatus', 'name', 'default_account'],
    ['0', 'Ann', 'Debtors'],
  ]);

  const account = new Importer('Account', fyo);
  account.assignedTemplateFields = [
    'Account.account_name',
    'Account.parent_books_account',
  ];
  account.valueMatrix = [[{ value: 'Petty Cash' }, { value: 'Cash' }]];
  assert.deepEqual(importRows(account), [
    ['docstatus', 'account_name', 'parent_books_account'],
    ['0', 'Petty Cash', 'Cash'],
  ]);
  // A doctype named by a field groups its rows by that field.
  assert.equal(account.getRowName(0), 'Petty Cash');
});

test('import cells are written as Frappe’s Data Import parses them', async () => {
  const importer = new Importer('SalesInvoice', fyo);
  importer.assignedTemplateFields = [
    'SalesInvoice.name',
    'SalesInvoice.date',
    'SalesInvoice.discount_after_tax',
    'SalesInvoiceItem.rate',
  ];
  importer.valueMatrix = [
    [
      { value: 'A' },
      { value: new Date(Date.UTC(2026, 8, 30, 4, 35)) },
      { value: true },
      { value: fyo.pesa(12.5) },
    ],
  ];

  assert.deepEqual(importRows(importer)[1], [
    '0',
    '2026-09-30 10:05:00.000',
    '1',
    '12.5',
  ]);
});

test('import datetimes are read as system time, whatever the browser’s time zone', async () => {
  // The system time zone is Asia/Kolkata; the browser is in Tokyo.
  process.env.TZ = 'Asia/Tokyo';
  const importer = new Importer('SalesInvoice', fyo);
  importer.selectFile(
    [
      'SalesInvoice.name,SalesInvoice.date',
      'A,2026-01-01',
      'B,2026-01-01 10:00:00',
      'C,2026-01-01T10:00:00+05:30',
    ].join('\n')
  );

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
  const importer = new Importer('Party', fyo);
  importer.assignedTemplateFields = ['Party.role', 'Party.name'];
  importer.valueMatrix = [
    [{ value: 'Customer' }, { value: 'A' }],
    [{ value: 'Customer' }, { value: 'B' }],
    [{ value: 'Customer' }, { value: 'C' }],
  ];

  importer.keepRows([1, 2]);

  assert.deepEqual(
    importer.valueMatrix.map((row) => row[1].value),
    ['B', 'C']
  );
  assert.deepEqual(importer.assignedTemplateFields, [
    'Party.role',
    'Party.name',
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
      'Item.name,Item.track_item,UomConversionItem.conversion_factor',
      'Pen,1,10',
    ].join('\n')
  );
  const cells = () =>
    importer.valueMatrix[0].map(({ value, error }) => [value, !!error]);
  importer.setCell(0, 0, 'Ink');
  importer.setCell(0, 1, false);
  importer.setCell(0, 2, 0);

  importer.setTemplateField(0, 'Item.item_code');
  importer.setTemplateField(1, 'Item.batch_series');
  importer.setTemplateField(2, 'Item.description');
  assert.deepEqual(cells(), [
    ['Ink', false],
    ['0', false],
    ['0', false],
  ]);

  importer.setTemplateField(1, 'Item.track_item');
  importer.setTemplateField(2, 'UomConversionItem.conversion_factor');
  assert.deepEqual(cells().slice(1), [
    [false, false],
    [0, false],
  ]);

  // A cleared cell is an edit too.
  importer.setCell(0, 0, '');
  importer.setTemplateField(0, 'Item.has_batch');
  assert.deepEqual(importer.valueMatrix[0][0], {
    value: null,
    rawValue: 'Pen',
    editedText: '',
  });
});

test('a short file row gets empty cells, which a column’s new field reads', () => {
  const importer = new Importer('Item', fyo);
  importer.selectFile(
    ['Item.name,Item.item_code,Item.track_item', 'Pen,Blue pen,1', 'Ink'].join(
      '\n'
    )
  );
  assert.deepEqual(
    importer.valueMatrix.map((row) => row.length),
    [3, 3]
  );

  importer.setTemplateField(2, 'Item.has_batch');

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
  const column = importer.assignedTemplateFields.indexOf('Item.track_item');

  importer.setTemplateField(column, 'Item.track_item');

  assert.equal(importer.valueMatrix[0][column].error, undefined);
});

test('a header matches its field whatever its case, as an older label did', () => {
  const importer = new Importer('Party', fyo);
  importer.selectFile('Tax Id,EMAIL\n29ABCDE1234F1Z5,ada@example.com\n');
  assert.deepEqual(
    importer.assignedTemplateFields.map((key) => key?.split('.')[1]),
    ['tax_id', 'email']
  );
});

test('a value spelled like a field key in another case is a value, not a header', () => {
  const importer = new Importer('Party', fyo);
  importer.selectFile('Tax ID,Email\nParty.TAX_ID,ada@example.com\n');
  assert.equal(importer.valueMatrix.length, 1);
  assert.equal(importer.assignedTemplateFields[1], 'Party.email');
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
