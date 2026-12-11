import { expect, test, type Page } from '@playwright/test';
import { insertDocument } from './helpers/records';
import { useBooksSession } from './helpers/session';

useBooksSession('/books/import-wizard');

// Imports commit their records, so each run names its own.
const run = Date.now();

async function selectImportFile(page: Page, importType: string, csv: string) {
  await page.getByRole('combobox').first().click();
  await page.getByRole('option', { name: importType, exact: true }).click();
  const chooser = page.waitForEvent('filechooser');
  await page.getByRole('button', { name: 'Select file', exact: true }).click();
  await (
    await chooser
  ).setFiles({
    name: 'import.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from(csv),
  });
  await page.getByRole('button', { name: 'Import data', exact: true }).click();
}

async function getDoc(page: Page, doctype: string, name: string) {
  const response = await page.request.get(
    `/api/resource/${doctype}/${encodeURIComponent(name)}`
  );
  expect(response.ok()).toBe(true);
  return (await response.json()).data;
}

test('Frappe’s Data Import saves the rows and lists what it imported', async ({
  page,
}) => {
  const names = [`Import Ann ${run}`, `Import Bob ${run}`];
  await selectImportFile(
    page,
    'Customer',
    `Customer Name,Default Account (Default Accounts)\n${names[0]},Debtors\n${names[1]},Debtors\n`
  );

  const results = page.getByRole('dialog', { name: 'Import complete' });
  await expect(results).toContainText('2 entries imported');
  for (const name of names) {
    await expect(results).toContainText(name);
  }
  const [row] = (await getDoc(page, 'Books Customer', names[1])).accounts;
  expect(row.account).toBe('Debtors');
});

test('links Frappe cannot find stop the import', async ({ page }) => {
  await selectImportFile(
    page,
    'Customer',
    `Customer Name,Default Account (Default Accounts)\nImport Cid ${run},Missing ${run}\n`
  );

  const error = page.getByRole('dialog', { name: 'Cannot import' });
  await expect(error).toContainText(
    `Following links do not exist: (Account, Missing ${run}).`
  );
});

test('rows of one invoice become one submitted invoice', async ({ page }) => {
  const item = `Import Pen ${run}`;
  await insertDocument(page, 'Books Item', {
    item_code: item,
    standard_rate: 10,
    item_defaults: [
      { income_account: 'Sales', expense_account: 'Cost of Goods Sold' },
    ],
  });
  await insertDocument(page, 'Books Customer', {
    customer_name: `Import Dan ${run}`,
  });
  await selectImportFile(
    page,
    'Sales Invoice',
    [
      'Invoice No,Number Series,Customer,Debit To,Date,Item (Items),Quantity (Items),Rate (Items)',
      `A,SINV-,Import Dan ${run},Debtors,2026-09-30,${item},2,10`,
      `A,,,,,${item},1,5`,
    ].join('\n')
  );
  await page.getByRole('button', { name: 'Yes', exact: true }).click();

  const results = page.getByRole('dialog', { name: 'Import complete' });
  await expect(results).toContainText('1 entry imported');
  const name = (await results.locator('p.break-words').first().textContent())!;
  const invoice = await getDoc(page, 'Books Sales Invoice', name.trim());
  expect(invoice.docstatus).toBe(1);
  expect(invoice.items.map((row: { qty: number }) => row.qty)).toEqual([2, 1]);
});

test('Fix Failed keeps only the rows Frappe could not save', async ({
  page,
}) => {
  const existing = `Import Eve ${run}`;
  await insertDocument(page, 'Books Customer', { customer_name: existing });
  await selectImportFile(
    page,
    'Customer',
    `Customer Name,Email Id\n${existing},eve@example.com\nImport Fay ${run},fay@example.com\n`
  );

  const results = page.getByRole('dialog', { name: 'Import complete' });
  await expect(results).toContainText('1 entry imported');
  await expect(results).toContainText('1 entry failed');
  await expect(results).toContainText(existing);
  await results
    .getByRole('button', { name: 'Fix failed', exact: true })
    .click();

  await expect(page.getByText('1 row added.')).toBeVisible();
  await expect(page.getByRole('textbox').first()).toHaveValue(existing);
});

test('a narrow window keeps the open import', async ({ page }) => {
  await page.getByRole('combobox').first().click();
  await page.getByRole('option', { name: 'Customer', exact: true }).click();
  await page.setViewportSize({ width: 600, height: 900 });

  await expect(page).toHaveURL(/\/books\/import-wizard/);
  await expect(page.getByRole('combobox').first()).toHaveValue('Customer');
});

test('a template file takes its entry type label', async ({ page }) => {
  await page.getByRole('combobox').first().click();
  await page
    .getByRole('option', { name: 'Sales Invoice', exact: true })
    .click();
  const download = page.waitForEvent('download');
  await page
    .getByRole('button', { name: 'Save template', exact: true })
    .click();

  expect((await download).suggestedFilename()).toBe(
    'Sales Invoice Template.csv'
  );
});

test('a large file mounts only the rows in view, and scrolls to its last', async ({
  page,
}) => {
  const rows = Array.from(
    { length: 1000 },
    (_, i) => `Big ${run} ${i},Debtors`
  );
  await page.getByRole('combobox').first().click();
  await page.getByRole('option', { name: 'Customer', exact: true }).click();
  const chooser = page.waitForEvent('filechooser');
  await page.getByRole('button', { name: 'Select file', exact: true }).click();
  await (
    await chooser
  ).setFiles({
    name: 'import.csv',
    mimeType: 'text/csv',
    buffer: Buffer.from(
      `Customer Name,Default Account (Default Accounts)\n${rows.join('\n')}\n`
    ),
  });

  await expect(page.getByText('1000 rows added.')).toBeVisible();
  const removeButtons = page.getByRole('button', { name: /^Remove row / });
  expect(await removeButtons.count()).toBeLessThan(50);

  const last = page.getByRole('button', {
    name: 'Remove row 1000',
    exact: true,
  });
  await removeButtons.first().hover();
  for (let i = 0; i < 40 && !(await last.isVisible()); i++) {
    await page.mouse.wheel(0, 20000);
  }
  await expect(last).toBeVisible();
});
