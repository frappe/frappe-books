import assert from 'node:assert/strict';
import { test } from 'node:test';
import { getBooksMeta } from './helpers/doctypes.mjs';
import { loadSaved, stubFrappe } from './helpers/frappe.mjs';
import {
  commonDocCancel,
  dialog,
  frappeModels,
  loadFrappeDocTypes,
  newFrappeDoc,
  registerFrappeModels,
} from './helpers/ui.mjs';

stubFrappe(({ body }) => ({ message: getBooksMeta(body.doctypes) }));
registerFrappeModels(frappeModels);
await loadFrappeDocTypes();

test('a submitted return stops an invoice cancel with the server error, before the cancel prompt', async () => {
  const dialogs = [];
  dialog.confirm = ({ title, actions }) => {
    dialogs.push(title);
    void actions[0].onClick();
  };
  dialog.danger = () => dialogs.push('cancel prompt');
  const message = {
    message: 'Cancel the returns of SINV-1001 first: SINV-1002.',
  };
  const invoice = newFrappeDoc('SalesInvoice', { name: 'SINV-1001' });
  await loadSaved(invoice, { docstatus: 1 });
  const requests = stubFrappe(() => ({
    status: 417,
    body: {
      exc_type: 'LinkExistsError',
      _server_messages: JSON.stringify([JSON.stringify(message)]),
    },
  }));

  assert.equal(await commonDocCancel(invoice), false);
  assert.deepEqual(dialogs, ['Link validation error']);
  assert.equal(requests.length, 1);
});
