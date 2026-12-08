import { expect, test, type Page } from '@playwright/test';
import { useBooksSession, waitForBooks } from './helpers/session';

useBooksSession();

test('a form asks before unload only while it has unsaved edits', async ({
  page,
}) => {
  await page.goto(`/books/edit/Customer/new-unload-${Date.now()}`);
  await waitForBooks(page);
  const name = page.getByRole('textbox', { name: /^Customer Name/ });
  await expect(name).toBeVisible();
  expect(await asksBeforeUnload(page)).toBe(false);

  await name.fill(`Unload Customer ${Date.now()}`);
  await name.press('Tab');
  await expect.poll(() => asksBeforeUnload(page)).toBe(true);

  await page.getByRole('button', { name: 'Save', exact: true }).click();
  await expect(page).toHaveURL(/\/books\/edit\/Customer\/Unload/);
  await expect.poll(() => asksBeforeUnload(page)).toBe(false);
});

test('an untouched open shift dialog asks nothing before unload', async ({
  page,
}) => {
  // No open shift, so the POS asks to open one.
  await page.route('**/*.get_open_shift', (route) =>
    route.fulfill({ json: { message: null } })
  );
  // The opening's preview lists the denominations the site counts cash in.
  await page.route('**/run_doc_method', async (route) => {
    const response = await route.fetch();
    const body = await response.json();
    const opening = body.docs?.[0];
    if (opening?.doctype === 'Books POS Opening Entry') {
      opening.opening_cash = [100, 500].map((denomination, idx) => ({
        doctype: 'Books Opening Cash',
        idx: idx + 1,
        denomination,
        count: 0,
      }));
    }

    await route.fulfill({ response, json: body });
  });
  await page.evaluate(() => {
    const app = (document.querySelector('#app') as any).__vue_app__;
    const fyo = app._context.mixins
      .find((m: any) => m.computed?.fyo)
      .computed.fyo();
    fyo.singles.POSSettings.warehouse = 'Stores';
    fyo.singles.POSSettings.cash_account = 'Fixture Cash';
    fyo.singles.POSSettings.write_off_account = 'Fixture Write Off';
    return app.config.globalProperties.$router.push('/pos');
  });

  const dialog = page.getByRole('dialog', { name: 'Open POS shift' });
  await expect(
    dialog.getByRole('textbox', { name: /^Count of .*500/ })
  ).toBeVisible();
  expect(await asksBeforeUnload(page)).toBe(false);
});

/** Whether a reload or a closed tab would ask first. */
function asksBeforeUnload(page: Page): Promise<boolean> {
  return page.evaluate(() => {
    const event = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(event);
    return event.defaultPrevented;
  });
}
