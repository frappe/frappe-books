import { t } from 'fyo';
import type { DocValue } from 'fyo/core/types';
import { ValidationError } from 'fyo/utils/errors';
import type { Item } from 'models/baseModels/Item/Item';
import { getStockShortfalls } from 'models/inventory/stockShortfalls';
import type { SalesInvoiceItem } from 'models/invoices/InvoiceItem';
import type { SalesInvoice } from 'models/invoices/SalesInvoice';
import { ModelNameEnum } from 'models/types';
import { FieldTypeEnum } from 'schemas/types';
import type { Money } from 'pesa';
import { parseNumericDraft } from 'src/components/POS/numericKeypad';
import type { POSItem } from 'src/components/POS/types';
import { askDocMethod } from 'src/frappe/api';
import { setChildDocIdx } from 'src/frappe/docValues';
import { getFrappeDoc } from 'src/frappe/documents';
import { fyo } from 'src/initFyo';
import { getErrorMessage } from 'src/utils';
import { safeParseFloat } from 'utils/index';
import type { POSPermissions } from './posSetup';

type QuantityField = 'stock_qty' | 'qty';
// The rate and the discount amount are per the row's unit, as its quantity is.
export type POSRowField =
  QuantityField | 'price_list_rate' | 'discount_amount' | 'discount_percentage';

/** How `addToCart` adds: from `batch` if given, and in the stock unit if `isStockQuantity`, as a scale barcode does. */
export type CartAddition = { batch?: string; isStockQuantity?: boolean };

/**
 * Adds `quantity` of a POS item to its cart row or to a new one, if the POS
 * location has the stock the item's rows then need. The quantity is in the
 * unit the cart shows, unless `isStockQuantity`.
 */
export function addToCart(
  sale: SalesInvoice,
  item: POSItem,
  quantity: number,
  addition: CartAddition = {}
): Promise<SalesInvoiceItem> {
  return queueCartChange(sale, () => {
    validateCartAddition(sale);
    return addItemQuantity(sale, item, quantity, addition);
  });
}

/** Removes a cart row; does nothing if it is gone by then. */
export function removeFromCart(row: SalesInvoiceItem) {
  return editCart(getSale(row), () => removeRow(row));
}

/**
 * Sets a cart row's quantity as the cart shows it, if the POS location can
 * supply it. The server picks serial numbers again when they no longer match.
 */
export function setCartQuantity(row: SalesInvoiceItem, quantity: number) {
  return editCart(getSale(row), () => writeCartQuantity(row, quantity));
}

/** Adds `step`, which may be negative, to a cart row's quantity; stepping below one unit does nothing. */
export function stepCartQuantity(row: SalesInvoiceItem, step: number) {
  return editCart(getSale(row), () => stepQuantity(row, step));
}

/** Sells a cart row in another unit; its stock quantity, and so its serial numbers, follow on the server. */
export function setCartUnit(row: SalesInvoiceItem, unit: string) {
  return editCart(getSale(row), () =>
    changeRow(row, ['uom'], () => row.set('uom', unit))
  );
}

/**
 * Sells a cart row from another batch, if the POS location has what the
 * item's rows from it then need. A preview meanwhile may pick serial
 * numbers, so a refused change gives them back too.
 */
export function setCartBatch(row: SalesInvoiceItem, batch: string) {
  return editCart(getSale(row), () =>
    changeRow(row, ['batch_no', 'serial_no'], async () => {
      if (!batch) {
        throw new ValidationError(t`Please select a batch first`);
      }

      await row.set('batch_no', batch);
      // A return brings stock back.
      if (!row.isReturn) {
        await validateStock(getSale(row), row.item_code as string, batch);
      }
    })
  );
}

/** Sets a cart row's serial numbers, one per line; they must cover its quantity. */
export function setCartSerialNumbers(
  row: SalesInvoiceItem,
  serialNumbers: string
) {
  return editCart(getSale(row), () =>
    changeRow(row, ['serial_no'], async () => {
      await row.set('serial_no', serialNumbers);
      validateSerialNumberCount(row);
    })
  );
}

/** Sets a cart row value as the cashier edits it; only the quantity field the cart shows is editable. */
export function setPOSRowValue(
  row: SalesInvoiceItem,
  field: POSRowField,
  value: number | Money
) {
  if (field === 'stock_qty' || field === 'qty') {
    return setCartQuantity(row, value as number);
  }

  // The server keeps a percentage or an amount per unit, as ERPNext does.
  return editCart(getSale(row), () =>
    changeRow(row, [field], async () => {
      await row.set(field, value);
      await validatePrices(row);
    })
  );
}

/** Sets a cart row value to a number typed on the keypad; the error to show, or '' once it is set. */
export async function setPOSRowDraft(
  row: SalesInvoiceItem,
  field: POSRowField,
  draft: string
): Promise<string> {
  const value = parseNumericDraft(draft);
  if (value === null) {
    return t`Enter a valid number.`;
  }

  const isCurrency = row.fieldMap[field]?.fieldtype === FieldTypeEnum.Currency;
  try {
    await setPOSRowValue(row, field, isCurrency ? fyo.pesa(value) : value);
    return '';
  } catch (error) {
    return getErrorMessage(error as Error, row);
  }
}

/** The server refuses a rate or discount of the row that the sale's save would. */
async function validatePrices(row: SalesInvoiceItem) {
  // The server previews the sale as edited, filling again what follows the edit.
  const sale = getSale(row);
  const document = sale.getMethodDocument({
    keepRowNames: true,
    clearServerFilled: true,
  });
  await askDocMethod('check_prices', document, {
    row: row.name,
    changed: sale.getChanged(),
  });
}

/** Resolves once the sale's cart changes are done, those queued meanwhile too. */
export async function whenCartSettled(sale: SalesInvoice) {
  let changes = cartChanges.get(sale);
  while (changes) {
    await changes;
    const next = cartChanges.get(sale);
    changes = next === changes ? undefined : next;
  }
}

/**
 * The sale's last cart change. Each runs after the ones before it, so fast
 * taps each read the cart the last one left.
 */
const cartChanges = new WeakMap<SalesInvoice, Promise<unknown>>();

function queueCartChange<T>(
  sale: SalesInvoice,
  change: () => Promise<T>
): Promise<T> {
  const result = (cartChanges.get(sale) ?? Promise.resolve()).then(change);
  cartChanges.set(
    sale,
    result.catch(() => undefined)
  );
  return result;
}

/** Queues a change of the sale's rows, which a submitted sale refuses. */
function editCart<T>(sale: SalesInvoice, change: () => Promise<T>) {
  return queueCartChange(sale, () => {
    if (sale.isSubmitted) {
      throw new ValidationError(
        t`Cannot change the items of a submitted invoice.`
      );
    }

    return change();
  });
}

/** A submitted sale and a return take no new items. */
export function validateCartAddition(sale: SalesInvoice) {
  if (sale.isSubmitted) {
    throw new ValidationError(t`Cannot add an item to a submitted invoice.`);
  }

  if (sale.isReturn) {
    throw new ValidationError(t`Unable to add an item to the return invoice.`);
  }
}

/**
 * Makes `edit`, then waits for the server to fill it. Any failure, of the
 * cart's checks, the server or the network, runs `undo`. No preview runs
 * until the edit and its checks pass or are undone, so none applies, say by
 * dropping a coupon, an edit they refuse.
 */
async function applyEdit(
  sale: SalesInvoice,
  edit: () => Promise<unknown>,
  undo: () => Promise<unknown>
) {
  await sale.holdPreviews(() => undoIfFailed(edit, undo));
  await undoIfFailed(() => sale.whenFilled(), undo);
}

async function undoIfFailed(
  step: () => Promise<unknown>,
  undo: () => Promise<unknown>
) {
  try {
    await step();
  } catch (error) {
    await undo();
    throw error;
  }
}

/**
 * Edits a row; a failed edit gives it back its `fields` without asking the
 * server, which then previews it as it was before the edit, not as edited.
 */
async function changeRow(
  row: SalesInvoiceItem,
  fields: string[],
  edit: () => Promise<unknown>
) {
  const previous = Object.fromEntries(
    fields.map((field) => [field, row[field] as DocValue])
  );
  const restorePreview = row.savePreviewState();
  await applyEdit(getSale(row), edit, async () => {
    Object.assign(row, previous);
    restorePreview();
  });
}

function getSale(row: SalesInvoiceItem): SalesInvoice {
  return row.parentdoc as SalesInvoice;
}

async function addItemQuantity(
  sale: SalesInvoice,
  item: POSItem,
  quantity: number,
  { batch, isStockQuantity = false }: CartAddition
): Promise<SalesInvoiceItem> {
  const row = getItemRows(sale, item.name, batch)[0];
  if (row) {
    await stepQuantity(
      row,
      isStockQuantity ? toCartQuantity(row, quantity) : quantity
    );
    return row;
  }

  return await addRow(sale, item.name, quantity, batch);
}

async function writeCartQuantity(row: SalesInvoiceItem, quantity: number) {
  if (!quantity || (quantity < 0 && !row.isReturn)) {
    throw new ValidationError(t`Quantity must be greater than zero.`);
  }

  const field = getQuantityField();
  const other = field === 'qty' ? 'stock_qty' : 'qty';
  // The server refuses some quantities too, such as part of a whole-number
  // unit. A preview during the stock check may pick serial numbers for the
  // refused quantity, so they go back too.
  await changeRow(row, [field, other, 'serial_no'], async () => {
    await writeQuantity(row, field, quantity);
    // A return brings stock back.
    if (!row.isReturn) {
      await validateStock(getSale(row), row.item_code as string, row.batch_no);
    }
  });
}

async function stepQuantity(row: SalesInvoiceItem, step: number) {
  const quantity = getCartRowQuantity(row) + step;
  if (quantity > 0) {
    await writeCartQuantity(row, quantity);
  }
}

/** Removes the row from where it is now, and puts it back there on a failure. */
async function removeRow(row: SalesInvoiceItem) {
  const sale = getSale(row);
  const index = sale.items?.indexOf(row) ?? -1;
  if (index < 0) {
    return;
  }

  await applyEdit(
    sale,
    () => sale.remove('items', index),
    async () => {
      const rows = [...(sale.items ?? [])];
      rows.splice(index, 0, row);
      setChildDocIdx(rows);
      sale.items = rows;
    }
  );
}

/**
 * A cart row's quantity as the cart shows it: in the row's unit with UOM
 * conversions, and unsigned on a return.
 */
/** The row values a cashier edits with the keypad: the quantity the cart shows, the rate and any discount. */
export function getPOSRowKeypadFields(withDiscount: boolean): POSRowField[] {
  const fields: POSRowField[] = [getQuantityField(), 'price_list_rate'];
  return withDiscount
    ? [...fields, 'discount_amount', 'discount_percentage']
    : fields;
}

export function getCartRowQuantity(row: SalesInvoiceItem): number {
  return Math.abs(row[getQuantityField()] ?? 0);
}

/** A cart row field's label, as the cart and its keypad show it. */
export function getPOSRowFieldLabel(
  row: SalesInvoiceItem,
  field: POSRowField
): string {
  if (field === 'qty') {
    return t`Transfer Quantity`;
  }

  // The stock quantity is the cart's quantity, whatever ERPNext's label for it.
  if (field === 'stock_qty') {
    return t`Quantity`;
  }

  // ERPNext's label, "Discount on Price List Rate (%)", does not fit a phone.
  if (field === 'discount_percentage') {
    return t`Discount %`;
  }

  return row.fieldMap[field]?.label;
}

export function isPOSRowFieldReadOnly(
  row: SalesInvoiceItem,
  field: POSRowField,
  permissions: POSPermissions
): boolean {
  if (row.is_free_item || row.parentdoc?.isSubmitted) {
    return true;
  }

  switch (field) {
    case 'stock_qty':
      return getQuantityField() !== 'stock_qty';
    case 'price_list_rate':
      return !permissions.canChangeRate;
    case 'discount_amount':
      return !permissions.canEditDiscount || (row.discount_percentage ?? 0) > 0;
    case 'discount_percentage':
      // The server works out a percentage's amount, which then stays editable as the percentage.
      return (
        !permissions.canEditDiscount ||
        (!row.discount_percentage && !row.discount_amount?.isZero())
      );
    default:
      return false;
  }
}

/** Each item's quantity in the cart, free items aside, as its rows show it. */
export function getQuantityByItem(sale: SalesInvoice): Record<string, number> {
  const quantities: Record<string, number> = {};
  for (const row of sale.items ?? []) {
    if (row.item_code && !row.is_free_item) {
      quantities[row.item_code] = safeParseFloat(
        (quantities[row.item_code] ?? 0) + getCartRowQuantity(row)
      );
    }
  }

  return quantities;
}

/** The quantity of the rows, as the cart shows them. */
export function getTotalQuantity(rows: SalesInvoiceItem[]): number {
  return rows.reduce(
    (total, row) => safeParseFloat(total + getCartRowQuantity(row)),
    0
  );
}

/** Checks a cart row has a serial number for each unit it sells or takes back. */
function validateSerialNumberCount(row: SalesInvoiceItem) {
  const quantity = Math.abs(row.stock_qty ?? 0);
  const count = getSerialNumberCount(row);
  if (count !== quantity) {
    throw new ValidationError(
      t`Need ${quantity} Serial Numbers for Item ${row.item_code!}. You have provided ${count}`
    );
  }
}

/** The quantity field the cart shows and edits: the quantity in the row's unit with UOM conversions. */
function getQuantityField(): QuantityField {
  return fyo.isFeatureOn('enable_uom_conversions') ? 'qty' : 'stock_qty';
}

/** A stock quantity in the unit the cart row shows. */
function toCartQuantity(row: SalesInvoiceItem, stockQuantity: number): number {
  if (getQuantityField() === 'stock_qty') {
    return stockQuantity;
  }

  return stockQuantity / (row.conversion_factor || 1);
}

/**
 * Sets the row's quantity in `field`. The other quantity shows at once, for
 * the stock check and the cart; the server derives it again, and signs both
 * as the sale takes them.
 */
async function writeQuantity(
  row: SalesInvoiceItem,
  field: QuantityField,
  quantity: number
) {
  await row.set(field, quantity);
  const factor = row.conversion_factor || 1;
  if (field === 'qty') {
    row.stock_qty = row.qty! * factor;
  } else {
    row.qty = row.stock_qty! / factor;
  }
}

/**
 * Checks the sale's POS location has the stock its rows of the item, from
 * `batch`, need, with the free rows the server prices them with. Another
 * item's shortfall does not block this edit.
 */
async function validateStock(
  sale: SalesInvoice,
  item: string,
  batch?: string | null
) {
  const doc = (await getFrappeDoc(ModelNameEnum.Item, item)) as Item;
  if (doc.has_batch_no && !batch) {
    throw new ValidationError(t`Please select a batch first`);
  }

  if (!doc.is_stock_item) {
    return;
  }

  const shortfall = (await getStockShortfalls(sale)).find(
    (row) => row.item_code === item && (row.batch_no ?? '') === (batch ?? '')
  );
  if (shortfall) {
    throw new ValidationError(shortfall.message);
  }
}

function getSerialNumberCount(row: SalesInvoiceItem): number {
  return (row.serial_no ?? '')
    .split('\n')
    .filter((serialNumber) => serialNumber.trim()).length;
}

/** The cart rows of `item` that are not free items, from `batch` if given. */
function getItemRows(
  sale: SalesInvoice,
  item?: string,
  batch?: string
): SalesInvoiceItem[] {
  return (sale.items ?? []).filter(
    (row) =>
      row.item_code === item &&
      !row.is_free_item &&
      (!batch || row.batch_no === batch)
  );
}

/**
 * A new row of the item, set as a cashier picks it, so the server prices it
 * and fills its details. A failure takes the row off again.
 */
async function addRow(
  sale: SalesInvoice,
  item: string,
  quantity: number,
  batch?: string
): Promise<SalesInvoiceItem> {
  await sale.append('items', { batch_no: batch });
  const row = sale.items!.at(-1)!;
  await applyEdit(
    sale,
    async () => {
      await row.set('item_code', item);
      await writeQuantity(row, getQuantityField(), quantity);
      await validateStock(sale, item, batch);
    },
    () => sale.remove('items', sale.items!.indexOf(row))
  );
  return row;
}
