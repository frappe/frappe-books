import assert from 'node:assert/strict';
import { test } from 'node:test';
import { getBooksMeta } from './helpers/doctypes.mjs';
import { stubFrappe } from './helpers/frappe.mjs';
import {
  frappeModels,
  getErrorMessage,
  LinkValidationError,
  loadFrappeDocTypes,
  registerFrappeModels,
} from './helpers/ui.mjs';

stubFrappe(({ body }) => ({ message: getBooksMeta(body.doctypes) }));
registerFrappeModels(frappeModels);
await loadFrappeDocTypes();

const invoice = { schemaName: 'SalesInvoice', name: 'SINV-1001' };

test("Frappe's link check names the linked record", () => {
  const error = new LinkValidationError(
    'Cannot delete or cancel because SINV-1001 is linked with Books Payment Entry <a href="#">PAY-1001</a>'
  );

  assert.equal(
    getErrorMessage(error, invoice),
    'Sales Invoice SINV-1001 is linked with Payment Entry PAY-1001.'
  );
});

test("another link error keeps the server's message", () => {
  const message = 'Cancel the returns of SINV-1001 first: SINV-1002.';

  assert.equal(
    getErrorMessage(new LinkValidationError(message), invoice),
    message
  );
});
