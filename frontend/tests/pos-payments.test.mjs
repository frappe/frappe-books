import assert from 'node:assert/strict';
import { test } from 'node:test';
import { loadFrappeModels } from './helpers/frappeModels.mjs';
import {
  frappeModels,
  fyo,
  getSchema,
  newFrappeDoc,
  pos,
} from './helpers/frappe.mjs';

const requests = await loadFrappeModels(frappeModels, ({ path }) =>
  path === '/api/method/frappe.client.get_list'
    ? { message: [{ parent: 'PAY-1001' }, { parent: 'PAY-1002' }] }
    : { data: [] }
);

test('the invoice form keeps the POS payment rows hidden, and saves them', () => {
  fyo.singles.AccountingSettings = {};
  const invoice = newFrappeDoc('SalesInvoice', {
    is_pos: true,
    payments: [{ mode_of_payment: 'Cash', amount: fyo.pesa(150) }],
  });
  const field = getSchema('SalesInvoice').fields.find(
    ({ fieldname }) => fieldname === 'payments'
  );

  assert.equal(invoice.getFieldState(field).hidden, true);
  const [payment] = invoice.getFrappeValues().payments;
  assert.deepEqual(
    [payment.mode_of_payment, Number(payment.amount)],
    ['Cash', 150]
  );
});

test('a paid sale names the payments that settle its invoice, oldest first', async () => {
  assert.deepEqual(await pos.getInvoicePayments('SINV-1001'), [
    'PAY-1001',
    'PAY-1002',
  ]);
  const { body } = requests.at(-1);
  assert.deepEqual(
    [body.doctype, body.parent, body.fields, body.order_by],
    [
      'Books Payment Entry Reference',
      'Books Payment Entry',
      ['parent'],
      'creation asc',
    ]
  );
  assert.deepEqual(body.filters, [
    ['reference_doctype', '=', 'Books Sales Invoice'],
    ['reference_name', '=', 'SINV-1001'],
  ]);
});

test("the cart lists the server's subtotal, discount and amount to pay", () => {
  fyo.singles.AccountingSettings = {};
  const invoice = newFrappeDoc('SalesInvoice', {
    is_pos: true,
    gross_total: fyo.pesa(200),
    total_discount: fyo.pesa(20),
    total_taxes_and_charges: fyo.pesa(18),
    payable_amount: fyo.pesa(198),
    items: [{ item_code: 'Tea', gross_amount: fyo.pesa(200) }],
  });

  assert.deepEqual(
    pos.getCostLines(invoice).map(({ value }) => value.float),
    [200, 20, 18]
  );
  assert.equal(pos.getPayableTotal(invoice).float, 198);
  assert.equal(pos.getRowGrossAmount(invoice.items[0]).float, 200);
});
