import { fyo } from 'src/initFyo';
import { newFrappeDoc } from 'src/frappe/documents';
import { getSingleSchemaNames } from 'src/frappe/registry';
import { loadFrappeFixture } from './frappe';

export const shift = { open: true };

export const products = [
  'Organic Assam Tea',
  'Roasted Arabica Coffee Beans',
  'Stoneware Coffee Mug',
  'Stainless Steel Tea Infuser',
  'Cotton Kitchen Towel',
  'Reusable Glass Water Bottle',
];

type Row = Record<string, any>;
type Filter = [string, string, unknown];

export const itemGroups = [
  'Beverages',
  'Kitchenware',
  'Tableware',
  'Gift Sets',
  'Seasonal Offers',
];

const items = products.map((name, index) => ({
  name,
  item_group: itemGroups[index < 2 ? 0 : 1],
  rate: 240 + index * 135,
  unit: 'Unit',
  availableQty: 24 + index,
  has_batch: 0,
  has_serial_number: 0,
}));

// Tea also sells in boxes of 50 (`fillBoxRow`).
Object.assign(items[0], {
  uom_conversions: [{ uom: 'Box', conversion_factor: 50 }],
});

/** Where POS sales ship from; the coffee batch has more stock elsewhere. */
const inventory = 'POS Counter';
const coffee = items[1];
Object.assign(coffee, { has_batch: 1, track_item: 1 });
const coffeeBatch = { name: 'COFFEE-2026-09', item: coffee.name };

const openingShift = {
  name: 'SHIFT-001',
  docstatus: 1,
  opening_date: '2026-09-06 09:00:00',
  opening_cash: [10, 20, 50, 100, 200, 500].map((denomination, index) => ({
    name: `cash-${index}`,
    denomination,
    count: 2,
  })),
  opening_amounts: [
    ['Cash', 1000],
    ['Credit Card', 0],
    ['Bank Transfer', 0],
    ['Store Cash', 500],
  ].map(([payment_method, amount]) => ({ payment_method, amount })),
};

/** Frappe's records by doctype, which the fixture's server answers from. */
const records: Record<string, Row[]> = {
  'Books Payment Method': [
    { name: 'Cash', type: 'Cash' },
    { name: 'Credit Card', type: 'Transfer' },
    { name: 'Bank Transfer', type: 'Transfer', requires_clearance_date: 1 },
    { name: 'Store Cash', type: 'Cash' },
    { name: 'Store UPI', type: 'Transfer' },
  ],
  'Books Item': items,
  'Books Item Group': itemGroups.map((name) => ({ name })),
  'Books Stock Ledger Entry': [
    ...items
      .filter((item) => item !== coffee)
      .map((item) => ({ item: item.name, quantity: item.availableQty })),
    ...[
      { location: inventory, quantity: 110 },
      { location: 'Warehouse', quantity: 40 },
    ].map((row) => ({ item: coffee.name, batch: coffeeBatch.name, ...row })),
  ],
  'Books Party': [
    {
      name: 'Aarav Shah',
      role: 'Customer',
      loyalty_program: 'Store Rewards',
      loyalty_points: 1250,
    },
  ],
  'Books Price List': [{ name: 'Retail' }, { name: 'Members' }],
  'Books Coupon Code': [{ name: 'FOSSCLUB' }, { name: 'EXPIRED' }],
  'Books Batch': [coffeeBatch],
  'Books Pos Opening Shift': [openingShift],
  'Books Sales Invoice': [
    ...Array.from({ length: 24 }, (_, index) => ({
      name: `SINV-2026-${String(index + 1).padStart(4, '0')}`,
      party: index % 2 ? 'Aarav Shah' : 'Meera Patel',
      date: '2026-09-06 10:00:00',
      grand_total: 1250,
      outstanding_amount: 0,
      docstatus: 1,
      is_pos: 1,
    })),
    {
      name: 'SINV-2026-HELD',
      party: 'Aarav Shah',
      date: '2026-09-06 11:00:00',
      grand_total: items[0].rate,
      outstanding_amount: items[0].rate,
      docstatus: 0,
      is_pos: 1,
      items: [
        {
          name: 'held-row',
          item: items[0].name,
          quantity: 1,
          transfer_quantity: 1,
          rate: items[0].rate,
          amount: items[0].rate,
          unit: 'Unit',
        },
      ],
    },
  ],
};

export async function preparePOSData() {
  await loadFrappeFixture(answer);
  // New settings documents, which the fixture fills in below.
  for (const name of getSingleSchemaNames()) {
    newFrappeDoc(name);
  }
  // The server serves it from Frappe's currency precision; it has no default.
  Object.assign(fyo.singles.SystemSettings!, { display_precision: 2 });
  Object.assign(fyo.singles.AccountingSettings!, {
    enable_invoice_returns: true,
    enable_coupon_code: true,
    enable_price_list: true,
    enable_item_enquiry: true,
    enable_loyalty_program: true,
    enable_discounting: true,
    enableitem_group: true,
  });
  Object.assign(fyo.singles.POSSettings!, {
    pos_ui: 'Modern',
    can_change_rate: true,
    can_edit_discount: true,
  });
  Object.assign(fyo.singles.InventorySettings!, {
    enable_uom_conversions: false,
  });
  Object.assign(fyo.singles.Defaults!, {
    pos_cash_denominations: [1, 2, 5, 10, 20, 50, 100, 200, 500].map(
      (value) => ({
        denomination: fyo.pesa(value),
      })
    ),
    save_button_colour: '',
    cancel_button_colour: '',
    held_button_colour: '',
    return_button_colour: '',
    pay_button_colour: '',
  });
  return items.map((item) => ({ ...item, rate: fyo.pesa(item.rate) }));
}

/** What the server answers each request the POS makes. */
function answer(path: string, body: Row, params: Row): unknown {
  const method = path.split('/').pop()!;
  const methods: Record<string, () => unknown> = {
    'frappe.client.get_list': () =>
      getPage(
        getList(body.doctype, body.filters),
        body.limit_start,
        body.limit_page_length
      ),
    'frappe.desk.search.search_widget': () => getList(body.doctype),
    get_open_shift: () => (shift.open ? openingShift.name : null),
    get_pos_profile: () => null,
    get_stock_location: () => inventory,
    get_sale_shortfalls: () => [],
  };
  const answerMethod = methods[method] ?? methods[method.split('.').pop()!];
  if (answerMethod) {
    return { message: answerMethod() };
  }

  if (method === 'run_doc_method') {
    const changed = (body.kwargs?.changed ?? []) as string[];
    return checkCoupons(body) ?? { docs: [preview(body.document, changed)] };
  }

  return { data: getDocuments(path, params) };
}

/** The server refuses the EXPIRED coupon when the POS checks coupons. */
function checkCoupons({ document, kwargs }: Row): Response | undefined {
  const codes = (document.coupons ?? []).map((row: Row) => row.coupons);
  if (kwargs?.check_coupons && codes.includes('EXPIRED')) {
    const message = 'Coupon EXPIRED has expired.';
    return Response.json(
      { errors: [{ type: 'ValidationError', message }] },
      { status: 417 }
    );
  }
}

/** A document by its path, a list by its query, or a count. */
function getDocuments(path: string, params: Row): unknown {
  const [, , , route, doctype, name] = path.split('/');
  if (route === 'doctype') {
    return getList(doctype, params.filters).length;
  }

  return name ? getRecord(doctype, name) : getList(doctype, params.filters);
}

/**
 * Totals as the server leaves them. A sale fills the checks it was sent
 * without, as Frappe sends every check, takes its customer's loyalty
 * program and points, and keeps a typed rate as the row's own. An opening
 * shift lists every payment method and its first cash row takes the counted
 * cash; a closing shift starts its count from the opening one, expects what
 * its shift opened with and shares the counted cash among the cash methods.
 */
function preview(document: Row, changed: string[] = []): Row {
  if (document.doctype === 'Books Sales Invoice') {
    const party = getRecord('Books Party', document.party);
    return {
      ...document,
      items: (document.items ?? []).map((row: Row) => ({
        ...row,
        is_manual_rate: changed.includes(`items.${row.name}.transfer_rate`)
          ? 1
          : row.is_manual_rate,
      })),
      make_auto_payment: document.make_auto_payment ?? 0,
      make_auto_stock_transfer: document.make_auto_stock_transfer ?? 0,
      loyalty_program: party?.loyalty_program ?? null,
      available_loyalty_points: party?.loyalty_points ?? 0,
    };
  }

  if (document.doctype === 'Books Pos Opening Shift') {
    if (!document.opening_amounts?.length) {
      document.opening_amounts = records['Books Payment Method'].map(
        ({ name }) => ({ payment_method: name, amount: 0 })
      );
    }
    const [cashRow] = getCashRows(document.opening_amounts);
    if (cashRow) {
      cashRow.amount = getCashTotal(document.opening_cash);
    }
    return document;
  }

  if (document.doctype !== 'Books Pos Closing Shift') {
    return document;
  }

  if (!document.closing_cash?.length) {
    document.closing_cash = openingShift.opening_cash.map(
      ({ denomination, count }) => ({ denomination, count })
    );
  }

  const counted = new Map(
    (document.closing_amounts ?? []).map((row: Row) => [
      row.payment_method,
      row,
    ])
  );
  const closingAmounts = openingShift.opening_amounts.map((row) => {
    const sent = (counted.get(row.payment_method) ?? {}) as Row;
    return {
      name: sent.name ?? null,
      payment_method: row.payment_method,
      opening_amount: row.amount,
      closing_amount: Number(sent.closing_amount ?? 0),
      expected_amount: row.amount,
    };
  });
  shareCountedCash(closingAmounts, getCashTotal(document.closing_cash));
  return {
    ...document,
    opening_shift: openingShift.name,
    closing_amounts: closingAmounts.map((row) => ({
      ...row,
      difference_amount: row.closing_amount - Number(row.expected_amount),
    })),
  };
}

/** Each cash method takes up to what it expects, the first also any surplus. */
function shareCountedCash(rows: Row[], counted: number) {
  const cashRows = getCashRows(rows);
  let remaining = counted;
  for (const row of cashRows) {
    row.closing_amount = Math.min(Math.max(row.expected_amount, 0), remaining);
    remaining -= row.closing_amount;
  }

  if (cashRows.length) {
    cashRows[0].closing_amount += remaining;
  }
}

function getCashRows(rows: Row[]): Row[] {
  const cashMethods = getList('Books Payment Method', [['type', '=', 'Cash']]);
  return rows.filter((row) =>
    cashMethods.some(({ name }) => name === row.payment_method)
  );
}

function getCashTotal(cash: Row[] = []): number {
  return cash.reduce(
    (total, row) => total + Number(row.denomination) * Number(row.count ?? 0),
    0
  );
}

function getRecord(doctype: string, name: string): Row | undefined {
  return records[doctype]?.find((row) => row.name === name);
}

/**
 * The doctype's records that match each `[field, operator, value]` filter on
 * a field they have; the items have no `track_item`, so every item lists.
 */
function getList(doctype: string, filters: Filter[] = []): Row[] {
  return (records[doctype] ?? []).filter((row) =>
    filters.every(
      ([field, operator, value]) =>
        !(field in row) || matches(row[field], operator, value)
    )
  );
}

/** The rows from `start`, `length` of them unless it is 0. */
function getPage(rows: Row[], start = 0, length = 0): Row[] {
  return rows.slice(start, length ? start + length : undefined);
}

function matches(actual: unknown, operator: string, value: unknown) {
  switch (operator) {
    case 'like':
      return String(actual ?? '')
        .toLowerCase()
        .includes(String(value).replaceAll('%', '').toLowerCase());
    case '=':
      return (actual ?? 0) == value;
    case '!=':
      return (actual ?? 0) != value;
    case 'in':
      return (value as unknown[]).includes(actual ?? 0);
    case 'is':
      return value === 'set' ? !!actual : !actual;
    default:
      return true;
  }
}
