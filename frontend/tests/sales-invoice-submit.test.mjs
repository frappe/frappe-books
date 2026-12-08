import assert from 'node:assert/strict';
import { test } from 'node:test';
import { getBooksMeta } from './helpers/doctypes.mjs';
import { loadSaved, stubFrappe } from './helpers/frappe.mjs';
import {
  commonDocSubmit,
  dialog,
  frappeModels,
  fyo,
  loadFrappeDocTypes,
  newFrappeDoc,
  registerFrappeModels,
  toast,
} from './helpers/ui.mjs';

stubFrappe(({ body }) => ({ message: getBooksMeta(body.doctypes) }));
registerFrappeModels(frappeModels);
await loadFrappeDocTypes();
fyo.singles.AccountingSettings = { enable_inventory: true };
toast.success = () => {};

/**
 * Submits a saved draft of Pen, short by one where it ships from, answering
 * Yes to every dialog. Returns the dialog titles and the document submitted.
 */
async function submitShortInvoice(makeDeliveryNote, values = {}) {
  const titles = [];
  dialog.confirm = ({ title, actions }) => {
    titles.push(title);
    void actions[0].onClick();
  };
  let submitted;
  stubFrappe(({ path, body }) => {
    if (body.method === 'get_stock_shortfalls') {
      return { data: [{ item_code: 'Pen', shortfall: 1 }] };
    }
    submitted = body.document;
    return { docs: [{ ...body.document, docstatus: 1 }] };
  });
  const invoice = newFrappeDoc('SalesInvoice', {
    name: 'SINV-1001',
    posting_date: new Date('2026-01-01T00:00:00Z'),
    make_auto_stock_transfer: makeDeliveryNote,
    items: [{ item_code: 'Pen', stock_qty: 2 }],
    ...values,
  });
  await loadSaved(invoice, { docstatus: 0 });
  assert.equal(await commonDocSubmit(invoice), true);
  return { titles, submitted };
}

test('a Yes to insufficient stock for the shipment submits the invoice without it', async () => {
  const { titles, submitted } = await submitShortInvoice(true);

  assert.deepEqual(titles, ['Insufficient quantity', 'Submit SINV-1001?']);
  assert.equal(submitted.make_auto_stock_transfer, 0);
});

test('an invoice that makes no shipment submits without a stock warning', async () => {
  const { titles, submitted } = await submitShortInvoice(false);

  assert.deepEqual(titles, ['Submit SINV-1001?']);
  assert.equal(submitted.make_auto_stock_transfer, 0);
});

test('a return brings stock back, so it submits without a stock warning', async () => {
  const { titles } = await submitShortInvoice(true, {
    return_against: 'SINV-0900',
  });

  assert.deepEqual(titles, ['Submit SINV-1001?']);
});

test('a stock check the server refuses shows its error and submits nothing', async () => {
  const titles = [];
  dialog.confirm = ({ title, actions }) => {
    titles.push(title);
    void actions[0]?.onClick();
  };
  const requests = stubFrappe(() => ({
    status: 417,
    body: { errors: [{ type: 'ValidationError', message: 'Not now' }] },
  }));
  const invoice = newFrappeDoc('SalesInvoice', {
    name: 'SINV-1001',
    make_auto_stock_transfer: true,
    items: [{ item_code: 'Pen', stock_qty: 2 }],
  });
  await loadSaved(invoice, { docstatus: 0 });

  assert.equal(await commonDocSubmit(invoice), false);
  assert.equal(titles.length, 1);
  assert.deepEqual(
    requests.map(({ body }) => body.method),
    ['get_stock_shortfalls']
  );
});

test('the submit prompt tells the payment a sale or purchase makes', async () => {
  fyo.singles.Defaults = {
    sales_payment_account: 'Cash',
    purchase_payment_account: 'Bank',
  };
  const messages = [];
  dialog.confirm = ({ message, actions }) => {
    messages.push(message.children.join(''));
    void actions[1].onClick();
  };
  for (const [schemaName, partyAccount] of [
    ['SalesInvoice', { debit_to: 'Debtors' }],
    ['PurchaseInvoice', { credit_to: 'Creditors' }],
  ]) {
    const invoice = newFrappeDoc(schemaName, {
      ...partyAccount,
      make_auto_payment: true,
      outstanding_amount: fyo.pesa(100),
    });
    clearTimeout(invoice._previewTimer);
    Object.assign(invoice, {
      docstatus: 0,
      _notInserted: false,
      _dirty: false,
    });
    await commonDocSubmit(invoice);
  }

  assert.match(
    messages[0],
    /from account "Debtors" to account "Cash" on Submit/
  );
  assert.match(
    messages[1],
    /from account "Bank" to account "Creditors" on Submit/
  );
});
