import assert from 'node:assert/strict';
import { test } from 'node:test';
import { getBooksMeta } from './helpers/doctypes.mjs';
import { stubFrappe } from './helpers/frappe.mjs';
import {
  frappeModels,
  getActionsForDoc,
  getGroupedActionsForDoc,
  loadFrappeDocTypes,
  newFrappeDoc,
  registerFrappeModels,
} from './helpers/ui.mjs';

stubFrappe(({ body }) => ({ message: getBooksMeta(body.doctypes) }));
registerFrappeModels(frappeModels);
await loadFrappeDocTypes();

test('a customer links to its General Ledger only once saved', async () => {
  const party = newFrappeDoc('Customer', { name: 'Acme' });
  const ledger = () =>
    getActionsForDoc(party).find(({ label }) => label === 'General Ledger');

  assert.equal(ledger(), undefined);
  party._notInserted = false;
  const routes = [];
  await ledger().action(party, { push: (route) => routes.push(route) });
  assert.deepEqual(routes, [
    {
      path: '/report/GeneralLedger',
      query: {
        defaultFilters: '{"partyType":"Books Customer","party":"Acme"}',
      },
    },
  ]);
});

test('a form groups its actions by name, then the rest, destructive ones last', (t) => {
  const party = newFrappeDoc('Customer', { name: 'Acme' });
  party._notInserted = false;
  t.mock.method(party.constructor, 'getActions', () => [
    { label: 'Block', theme: 'red', group: 'View', action() {} },
    { label: 'Send', action() {} },
    { label: 'Ledger', group: 'View', action() {} },
  ]);

  const groups = getGroupedActionsForDoc(party).map(({ group, actions }) => [
    group,
    actions.map(({ label }) => label),
  ]);

  assert.deepEqual(groups, [
    ['Create', ['Duplicate', 'New entry']],
    ['View', ['Ledger']],
    ['', ['Send']],
    ['', ['Block', 'Delete']],
  ]);
});
