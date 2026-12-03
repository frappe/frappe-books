import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { getBooksMeta } from './helpers/doctypes.mjs';
import {
  frappeModels,
  fyo,
  getFrappeDoc,
  getSchema,
  loadFrappeDocTypes,
  loadSaved,
  newFrappeDoc,
  registerFrappeModels,
  stubFrappe,
} from './helpers/frappe.mjs';
import { baseTemplate } from '../src/utils/printFormats.ts';
import { getStandaloneModelNames } from './helpers/frappeModels.mjs';
import { getLayout } from './helpers/models.mjs';
import { previousForms } from './helpers/previousForms.mjs';

stubFrappe(({ path, body }) =>
  path.endsWith('get_books_meta')
    ? { message: getBooksMeta(body.doctypes) }
    : { data: [] }
);
registerFrappeModels(frappeModels);
await loadFrappeDocTypes();

const hidden = (doc, fieldname) =>
  doc.getFieldState(doc.fieldMap[fieldname]).hidden;
const readOnly = (doc, fieldname) =>
  doc.getFieldState(doc.fieldMap[fieldname]).readOnly;
const fieldnames = (schemaName) =>
  getSchema(schemaName)
    .fields.filter((field) => !field.meta)
    .map(({ fieldname }) => fieldname);

test('each Get Started task is checked by a Books Get Started field', async () => {
  const config = readFileSync(
    new URL('../src/utils/getStartedConfig.ts', import.meta.url),
    'utf8'
  );
  const tasks = [...config.matchAll(/fieldname: '(\w+)'/g)].map(
    ([, fieldname]) => fieldname
  );
  assert.equal(tasks.length, 12);
  assert.deepEqual(
    tasks.filter((fieldname) => !fieldnames('GetStarted').includes(fieldname)),
    []
  );

  stubFrappe(() => ({
    data: { name: 'Books Get Started', sales_item_created: 1 },
  }));
  const getStarted = await getFrappeDoc('GetStarted', 'GetStarted');
  assert.equal(getStarted.get('sales_item_created'), true);
  assert.equal(fyo.singles.GetStarted, getStarted);
});

test('POS Settings hide barcode fields as the features they need are off', async () => {
  fyo.singles.InventorySettings = { show_barcode_field: false };
  fyo.singles.AccountingSettings = {};
  const settings = newFrappeDoc('POSSettings');
  assert.equal(hidden(settings, 'weight_enabled_barcode'), true);
  // An inventory POS can list all items too.
  assert.equal(hidden(settings, 'item_visibility'), false);

  fyo.singles.InventorySettings = { show_barcode_field: true };
  fyo.singles.AccountingSettings = {
    enable_point_of_sale_with_out_inventory: true,
  };
  assert.equal(hidden(settings, 'weight_enabled_barcode'), false);
  assert.equal(hidden(settings, 'check_digits'), true);
  await settings.set('weight_enabled_barcode', true);
  assert.equal(hidden(settings, 'check_digits'), false);
  assert.equal(hidden(settings, 'item_code_digits'), false);
  assert.equal(hidden(settings, 'item_weight_digits'), false);
});

test('a saved inventory feature cannot be turned off; an unsaved one can', async () => {
  const features = [
    'show_barcode_field',
    'enable_batches',
    'enable_serial_number',
    'enable_uom_conversions',
  ];
  stubFrappe(() => ({
    data: {
      name: 'Books Inventory Settings',
      ...Object.fromEntries(features.map((fieldname) => [fieldname, 1])),
      enable_point_of_sale: 1,
    },
  }));
  const saved = newFrappeDoc('InventorySettings');
  await saved.load();
  const settings = newFrappeDoc('InventorySettings');
  for (const fieldname of features) {
    assert.equal(readOnly(saved, fieldname), true);
    await settings.set(fieldname, true);
    assert.equal(readOnly(settings, fieldname), false);
  }

  assert.equal(readOnly(saved, 'enable_point_of_sale'), false);
});

test('the rules of each Frappe-backed model name fields of its DocType', () => {
  const problems = getStandaloneModelNames().flatMap((schemaName) => {
    const Model = frappeModels[schemaName];
    const known = fieldnames(schemaName);
    const doc = newFrappeDoc(schemaName);
    const maps = {
      filters: Model.filters,
      createFilters: Model.createFilters,
      hidden: doc.hidden,
      readOnly: doc.readOnly,
      validations: doc.validations,
    };
    return Object.entries(maps).flatMap(([map, rules]) =>
      Object.keys(rules ?? {})
        .filter((fieldname) => !known.includes(fieldname))
        .map((fieldname) => `${schemaName}.${map}.${fieldname}`)
    );
  });
  assert.deepEqual(problems, []);
});

test('Defaults hide inventory and POS fields as those features are off', () => {
  fyo.singles.AccountingSettings = {};
  fyo.singles.InventorySettings = {};
  const defaults = newFrappeDoc('Defaults');
  const gated = [
    'delivery_note_location',
    'purchase_receipt_location',
    'delivery_note_terms',
    'pos_customer',
    'pos_print_template',
  ];
  for (const fieldname of gated) {
    assert.equal(hidden(defaults, fieldname), true, fieldname);
  }
  assert.equal(hidden(defaults, 'sales_invoice_terms'), false);

  fyo.singles.AccountingSettings = { enable_inventory: true };
  fyo.singles.InventorySettings = { enable_point_of_sale: true };
  for (const fieldname of [...gated, 'pos_cash_denominations']) {
    assert.equal(hidden(defaults, fieldname), false, fieldname);
  }
});

test('Defaults and POS profiles offer colours for the POS buttons that use them', () => {
  for (const schemaName of ['Defaults', 'POSProfile']) {
    const colourFields = getSchema(schemaName).fields.filter(({ fieldname }) =>
      fieldname.endsWith('_button_colour')
    );
    assert.deepEqual(
      colourFields.map(({ fieldname }) => fieldname),
      ['save', 'cancel', 'held', 'return', 'pay'].map(
        (action) => `${action}_button_colour`
      )
    );
    for (const { fieldname, options } of colourFields) {
      assert.deepEqual(options, previousForms.colors.Buttons, fieldname);
    }
  }
});

test('the General and Company tabs show the fields, placeholders and sections they showed', () => {
  const layout = (schemaName) =>
    getSchema(schemaName)
      .fields.filter((field) => !field.meta && !field.hidden)
      .map(({ fieldname, placeholder, section, readOnly }) =>
        [fieldname, placeholder ?? '', section, readOnly ? 'read only' : '']
          .join(' | ')
          .trim()
      );
  assert.deepEqual(layout('AccountingSettings').slice(0, 3), [
    'fullname |  | Default |',
    'bank_name |  | Default | read only',
    'country | Select Country | Default | read only',
  ]);
  assert.deepEqual(layout('AccountingSettings').slice(-1), [
    'gstin | 27AAAAA0000A1Z5 | Default |',
  ]);
  // The Company tab hides country and currency, which are System Settings'.
  assert.deepEqual(layout('Company').slice(0, 8), [
    'company_name |  | Details | read only',
    'abbr |  | Details | read only',
    'email |  | Details |',
    'tax_id | CHE-123.456.789 | Details |',
    'default_receivable_account |  | Accounts |',
    'default_payable_account |  | Accounts |',
    'default_income_account |  | Accounts |',
    'write_off_account |  | Accounts |',
  ]);
});

test('settings show the regional tax ID of the company country', async () => {
  const settings = newFrappeDoc('AccountingSettings', { country: 'India' });
  const company = newFrappeDoc('Company', { country: 'India' });
  assert.equal(hidden(settings, 'gstin'), false);
  assert.equal(hidden(company, 'tax_id'), true);

  await settings.set('country', 'Switzerland');
  await company.set('country', 'Switzerland');
  assert.equal(hidden(settings, 'gstin'), true);
  assert.equal(hidden(company, 'tax_id'), false);
});

test('discounts lead to pricing rules, then coupons, and stay on once on', async () => {
  const settings = newFrappeDoc('AccountingSettings');
  const company = newFrappeDoc('Company');
  assert.equal(hidden(company, 'default_discount_account'), true);
  assert.equal(hidden(settings, 'enable_pricing_rule'), true);

  await settings.set('enable_discounts_and_margin', true);
  assert.equal(hidden(company, 'default_discount_account'), false);
  assert.equal(hidden(settings, 'enable_pricing_rule'), false);
  assert.equal(hidden(settings, 'enable_coupon_code'), true);

  await settings.set('enable_pricing_rule', true);
  assert.equal(hidden(settings, 'enable_coupon_code'), false);
  assert.equal(readOnly(settings, 'enable_pricing_rule'), false);
});

test('a switch that stays on locks once saved, not when checked before Save', async () => {
  const checks = getSchema('AccountingSettings').fields.filter(
    ({ fieldtype }) => fieldtype === 'Check'
  );
  stubFrappe(() => ({
    data: {
      name: 'Books Accounting Settings',
      ...Object.fromEntries(checks.map(({ fieldname }) => [fieldname, 0])),
      enable_inventory: 1,
    },
  }));
  const settings = newFrappeDoc('AccountingSettings');
  await settings.load();
  assert.equal(readOnly(settings, 'enable_inventory'), true);

  await settings.set('enable_discounts_and_margin', true);
  assert.equal(readOnly(settings, 'enable_discounts_and_margin'), false);
  await settings.set('enable_discounts_and_margin', false);
  assert.equal(settings.enable_discounts_and_margin, false);
});

test('the System tab offers sample dates and takes custom formats and locales', async () => {
  const field = (fieldname) =>
    getSchema('SystemSettings').fields.find((f) => f.fieldname === fieldname);
  assert.deepEqual(field('date_format').options.slice(0, 2), [
    { value: 'dd/MM/yyyy', label: '23/03/2022' },
    { value: 'MM/dd/yyyy', label: '03/23/2022' },
  ]);
  assert.equal(field('currency').readOnly, true);
  assert.equal(field('currency_precision').maxvalue, 9);
  assert.deepEqual(fieldnames('SystemSettings').slice(4, 8), [
    'locale',
    'currency_precision',
    'currency',
    'internal_precision',
  ]);

  const settings = newFrappeDoc('SystemSettings');
  await settings.set('date_format', 'EEE, d MMM y');
  await settings.set('locale', 'de-CH');
  await assert.rejects(
    settings.set('currency_precision', 10),
    /between 0 and 9/
  );
});

test("a System tab save that changes the display precision then sets Frappe's", async () => {
  const settings = newFrappeDoc('SystemSettings');
  const saved = { ...settings.getFrappeValues(), currency_precision: 2 };
  const requests = stubFrappe(({ method, body }) => {
    if (method === 'GET') {
      return { data: saved };
    }

    return method === 'PUT' ? { data: body } : { message: null };
  });
  await settings.load();
  await assert.rejects(
    settings.set('currency_precision', ''),
    /between 0 and 9/
  );
  await settings.set('locale', 'de-CH');

  requests.length = 0;
  await settings.sync();
  assert.deepEqual(
    requests.map(({ method }) => method),
    ['PUT']
  );

  await settings.set('currency_precision', 3);
  requests.length = 0;
  await settings.sync();
  const [save, setPrecision, reload] = requests;
  assert.equal(reload.method, 'GET');
  assert.equal(
    setPrecision.path,
    '/api/method/frappe_books.frappe_books.doctype.books_system_settings.books_system_settings.set_display_precision'
  );
  assert.deepEqual(setPrecision.body, { currency_precision: 3 });
  assert.deepEqual(
    [save.method, save.path],
    ['PUT', '/api/v2/document/Books System Settings/Books System Settings']
  );
});

test('a failed System tab save leaves the display precision alone', async () => {
  const settings = newFrappeDoc('SystemSettings');
  const saved = { ...settings.getFrappeValues(), currency_precision: 2 };
  const requests = stubFrappe(({ method }) => {
    if (method === 'PUT') {
      return { status: 417, body: { errors: [{ message: 'Invalid locale' }] } };
    }

    return method === 'GET' ? { data: saved } : { message: null };
  });
  await settings.load();
  await settings.set('currency_precision', 3);

  requests.length = 0;
  await assert.rejects(settings.sync());
  assert.deepEqual(
    requests.map(({ method }) => method),
    ['PUT']
  );
});

test('only users who can write System Settings change what Frappe formats with', async () => {
  const settings = newFrappeDoc('SystemSettings');
  await loadSaved(settings);
  const permissions = fyo.store.permissions;
  const canWrite = ['Books System Settings'];
  fyo.store.permissions = {
    doctypes: { SystemSettings: 'Books System Settings' },
    user: { can_write: canWrite },
  };

  const formats = ['currency_precision', 'date_format', 'locale'];
  for (const fieldname of formats) {
    assert.equal(readOnly(settings, fieldname), true, fieldname);
  }
  assert.equal(readOnly(settings, 'hide_get_started'), false);
  canWrite.push('System Settings');
  for (const fieldname of formats) {
    assert.equal(readOnly(settings, fieldname), false, fieldname);
  }
  fyo.store.permissions = permissions;
});

test('only the Print tab offers a terms and conditions switch', () => {
  assert.equal(
    fieldnames('SystemSettings').includes('display_terms_and_conditions'),
    false
  );
  assert.equal(
    fieldnames('PrintSettings').includes('displaytermsandconditions'),
    true
  );
});

test('the setup wizard shows the fields, placeholders and sections it showed', () => {
  const layout = getSchema('SetupWizard')
    .fields.filter((field) => !field.meta && !field.hidden)
    .map(({ fieldname, placeholder, section }) =>
      [fieldname, placeholder ?? '', section].join(' | ')
    );
  assert.deepEqual(layout, [
    'logo |  | Default',
    'company_name | Company Name | Default',
    'fullname | John Doe | Default',
    'email | john@doe.com | Default',
    'country | Select Country | Locale',
    'currency | Currency | Locale',
    'bank_name | Prime Bank | Accounting',
    'chart_of_accounts | Select CoA | Accounting',
    'fiscal_year_start | Fiscal Year Start Date | Accounting',
    'fiscal_year_end | Fiscal Year End Date | Accounting',
  ]);
  assert.equal(frappeModels.SetupWizard.previewMethod, 'preview');
});

test('the Print tab shows the fields, placeholders, colours and sections it showed', () => {
  assert.deepEqual(
    getLayout(getSchema('PrintSettings')),
    previousForms.layouts.PrintSettings
  );
  const color = getSchema('PrintSettings').fields.find(
    ({ fieldname }) => fieldname === 'color'
  );
  assert.deepEqual(color.options, previousForms.colors.PrintSettings);

  const settings = newFrappeDoc('PrintSettings');
  assert.equal(hidden(settings, 'terms_and_conditions'), true);
  settings.displaytermsandconditions = true;
  assert.equal(hidden(settings, 'terms_and_conditions'), false);
});

test("the Print tab font is Frappe's print font, set through its method when changed", async () => {
  const settings = newFrappeDoc('PrintSettings');
  const saved = { ...settings.getFrappeValues(), font: 'Arial' };
  const requests = stubFrappe(({ method, body }) => {
    if (method === 'GET') {
      return { data: saved };
    }

    return method === 'PUT' ? { data: body } : { message: null };
  });
  await settings.load();
  assert.deepEqual(
    getSchema('PrintSettings')
      .fields.find(({ fieldname }) => fieldname === 'font')
      .options.map(({ value }) => value),
    [
      'Default',
      'Helvetica Neue',
      'Arial',
      'Helvetica',
      'Inter',
      'Verdana',
      'Monospace',
    ]
  );

  await settings.set('company_name', 'Lin Traders');
  requests.length = 0;
  await settings.sync();
  assert.deepEqual(
    requests.map(({ method }) => method),
    ['PUT']
  );

  await settings.set('font', 'Monospace');
  requests.length = 0;
  await settings.sync();
  assert.deepEqual(requests.map(({ path, body }) => [path, body]).slice(1, 2), [
    [
      '/api/method/frappe_books.frappe_books.doctype.books_print_settings.books_print_settings.set_font',
      { font: 'Monospace' },
    ],
  ]);

  const permissions = fyo.store.permissions;
  const canWrite = ['Books Print Settings'];
  fyo.store.permissions = {
    doctypes: { PrintSettings: 'Books Print Settings' },
    user: { can_write: canWrite },
  };
  assert.equal(readOnly(settings, 'font'), true);
  assert.equal(readOnly(settings, 'company_name'), false);
  canWrite.push('Print Settings');
  assert.equal(readOnly(settings, 'font'), false);
  fyo.store.permissions = permissions;
});

test("a new template prints in Frappe's print font", () => {
  assert.equal(baseTemplate.includes('font-family'), false);
});
