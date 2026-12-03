import assert from 'node:assert/strict';
import { test } from 'node:test';
import { stubFrappe } from './helpers/frappe.mjs';
import { GetStarted, fyo } from './helpers/ui.mjs';

function makePage() {
  const page = {};
  for (const [name, method] of Object.entries(GetStarted.methods)) {
    page[name] = method.bind(page);
  }
  return page;
}

/** Singles that record their reloads. */
function setSingles() {
  const loaded = [];
  for (const schemaName of ['GetStarted', 'SystemSettings']) {
    fyo.singles[schemaName] = { load: async () => loaded.push(schemaName) };
  }
  return loaded;
}

test('Get Started asks the server to hide it, which it does once every task is done', async () => {
  const page = makePage();
  for (const isDone of [false, true]) {
    const requests = stubFrappe(() => ({ message: isDone }));
    const loaded = setSingles();
    await page.hideWhenComplete();

    assert.deepEqual(
      requests.map(({ method, path }) => [method, path.split('.').at(-1)]),
      [['POST', 'complete_onboarding']]
    );
    assert.deepEqual(loaded, isDone ? ['GetStarted', 'SystemSettings'] : []);
  }
});
