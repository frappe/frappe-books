import { expect, test } from '@playwright/test';
import { insertDocument } from './helpers/records';
import { useBooksSession, waitForBooks } from './helpers/session';

useBooksSession();

test('a list the user may not read says so, with no failed request', async ({
  page,
  browser,
  baseURL,
}) => {
  // A Books Cashier may not read purchase invoices.
  const email = `list-access-${Date.now()}@example.com`;
  const password = `Cashier#${Date.now()}`;
  await insertDocument(page, 'User', {
    email,
    first_name: 'List Access',
    send_welcome_email: 0,
    new_password: password,
    roles: [{ role: 'Books Cashier' }],
  });

  const context = await browser.newContext({ baseURL });
  const cashier = await context.newPage();
  const login = await cashier.request.post('/api/method/login', {
    form: { usr: email, pwd: password },
  });
  expect(login.ok()).toBe(true);
  const failed: string[] = [];
  cashier.on('response', (response) => {
    if (response.status() >= 400) {
      failed.push(response.url());
    }
  });

  await cashier.goto('/books/list/PurchaseInvoice');
  await waitForBooks(cashier);
  await expect(
    cashier.getByText("You don't have access to Purchase Invoice")
  ).toBeVisible();
  await expect(cashier.getByText('No entries found')).toHaveCount(0);
  expect(failed).toEqual([]);
  await context.close();
});
