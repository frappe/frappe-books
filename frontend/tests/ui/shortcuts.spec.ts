import { expect, test, type Page } from '@playwright/test';
import { insertDocument } from './helpers/records';
import { useBooksSession, waitForBooks } from './helpers/session';

useBooksSession('/books/list/SalesInvoice');

test('the new entry shortcut opens a new document', async ({ page }) => {
  await expect(
    page.getByRole('button', { name: 'New', exact: true })
  ).toBeVisible();

  await page.keyboard.press('ControlOrMeta+n');
  await expect(page).toHaveURL(/\/books\/edit\/SalesInvoice\/New/);
});

test('the back shortcut returns to the previous page', async ({ page }) => {
  await page.keyboard.press('ControlOrMeta+n');
  await expect(page).toHaveURL(/\/books\/edit\/SalesInvoice\/New/);

  await page.keyboard.press('Shift+Backspace');
  await expect(page).toHaveURL(/\/books\/list\/SalesInvoice$/);
});

test('Ctrl+Backspace in a field deletes a word, not the record', async ({
  page,
}) => {
  const name = await openSavedItem(page, 'Shortcut Word');
  const field = description(page);
  await field.press('End');
  await field.press('Control+Backspace');

  await expect(field).toHaveValue(name.replace(/\S+$/, ''));
  await expect(page.getByRole('dialog')).toHaveCount(0);
});

test('deleting a record opened by link opens its list', async ({ page }) => {
  const name = await openSavedItem(page, 'Shortcut Delete');
  await page.keyboard.press('ControlOrMeta+Backspace');
  await page
    .getByRole('dialog', { name: `Delete ${name}?` })
    .getByRole('button', { name: 'Delete', exact: true })
    .click();

  await expect(page).toHaveURL(/\/books\/list\/Item$/);
});

const description = (page: Page) =>
  page.getByRole('textbox', { name: 'Description', exact: true });

/** Opens a saved item by its link, as from a bookmark. */
async function openSavedItem(page: Page, label: string): Promise<string> {
  const name = `${label} ${Date.now()}`;
  await insertDocument(page, 'Books Item', {
    name,
    rate: 10,
    description: name,
  });
  await page.goto(`/books/edit/Item/${encodeURIComponent(name)}`);
  await waitForBooks(page);
  await expect(description(page)).toHaveValue(name);
  return name;
}
