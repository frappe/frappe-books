import assert from 'node:assert/strict';
import { test } from 'node:test';
import { getLayout, loadFrappeModels } from './helpers/frappeModels.mjs';
import {
  frappeModels,
  fyo,
  getSchema,
  pos,
  posSetup,
} from './helpers/frappe.mjs';

const profile = {
  name: 'Counter 1',
  item_visibility: 'Non-Inventory Items',
  allow_rate_change: 1,
  allow_discount_change: 0,
  ignore_pricing_rule: 1,
};
const POS_PROFILE =
  'frappe_books.frappe_books.doctype.books_pos_opening_entry.books_pos_opening_entry.get_pos_profile';
let profileName = null;
const requests = await loadFrappeModels(frappeModels, ({ path }) => {
  if (path === `/api/method/${POS_PROFILE}`) {
    return { message: profileName };
  }

  return path.endsWith('/Books POS Profile/Counter 1')
    ? { data: profile }
    : { data: [] };
});

test('the POS profile form shows the fields and quick edit fields it showed', () => {
  assert.deepEqual(getLayout('POSProfile').slice(0, 4), [
    'name | Profile |  | Default',
    'customer | POS Customer |  | Default',
    'warehouse | Warehouse |  | Default',
    'print_format | Print Format |  | Default',
  ]);
  assert.equal(
    getLayout('POSProfile').at(-1),
    'pay_button_colour | Pay Button Colour | Select Colour | Colour'
  );
  assert.deepEqual(getSchema('POSProfile').quickEditFields, [
    'name',
    'customer',
    'warehouse',
    'print_format',
    'item_visibility',
    'allow_rate_change',
    'hide_unavailable_items',
    'allow_discount_change',
    'ignore_pricing_rule',
  ]);
});

test('the POS reads what its profile allows and lists, else POS Settings', async () => {
  fyo.singles.POSSettings = {
    allow_rate_change: false,
    allow_discount_change: true,
    item_visibility: 'Inventory Items',
  };
  assert.deepEqual(posSetup.getPOSPermissions(), {
    canChangeRate: false,
    canEditDiscount: true,
    canUseCoupons: true,
  });
  assert.equal(posSetup.getItemVisibility(), 'Inventory Items');
  assert.equal(requests.length, 0);

  // The server names the profile of the user's shift.
  profileName = 'Counter 1';
  const profile = await posSetup.getPOSProfile();
  assert.deepEqual(posSetup.getPOSPermissions(profile), {
    canChangeRate: true,
    canEditDiscount: false,
    canUseCoupons: false,
  });
  assert.equal(posSetup.getItemVisibility(profile), 'Non-Inventory Items');
});

test('a POS setting is all from the profile, as on the server; the warehouse and button colours fall back one by one', () => {
  fyo.singles.POSSettings = {
    hide_unavailable_items: true,
    warehouse: 'Stores',
  };
  fyo.singles.Defaults = { pay_button_colour: '#86efac' };
  const empty = { hide_unavailable_items: 0 };
  assert.equal(posSetup.getPOSSetting(null, 'hide_unavailable_items'), true);
  assert.equal(posSetup.getPOSSetting(empty, 'hide_unavailable_items'), 0);

  assert.equal(posSetup.getPOSWarehouse(empty), 'Stores');
  assert.equal(posSetup.getPOSWarehouse({ warehouse: 'Shop' }), 'Shop');
  assert.equal(posSetup.getPOSButtonColour(empty, 'pay'), '#86efac');
  assert.equal(
    posSetup.getPOSButtonColour({ pay_button_colour: '#f98080' }, 'pay'),
    '#f98080'
  );
});

test('All Items lists stock and service items, hiding only stock that is out', () => {
  assert.deepEqual(pos.getPOSItemFilters('All Items', 'Drinks'), [
    ['item_group', '=', 'Drinks'],
  ]);

  const items = [
    { name: 'Tea', is_stock_item: 1 },
    { name: 'Coffee', is_stock_item: 1 },
    { name: 'Gift Wrapping', is_stock_item: 0 },
  ];
  const quantities = { Tea: { availableQty: 3 } };
  const listed = (hideUnavailable) =>
    pos
      .getListedPOSItems(items, quantities, hideUnavailable)
      .map(({ name }) => name);
  assert.deepEqual(listed(false), ['Tea', 'Coffee', 'Gift Wrapping']);
  assert.deepEqual(listed(true), ['Tea', 'Gift Wrapping']);
});
