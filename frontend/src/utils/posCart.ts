import { t } from 'fyo';
import type { DocValue } from 'fyo/core/types';
import { ValidationError } from 'fyo/utils/errors';
import type { Item } from 'models/baseModels/Item/Item';
import type { ItemQuantity } from 'models/inventory/insufficientStock';
import { validatePOSStock } from 'models/inventory/posStock';
import type { SalesInvoiceItem } from 'models/invoices/InvoiceItem';
import type { SalesInvoice } from 'models/invoices/SalesInvoice';
import { ModelNameEnum } from 'models/types';
import { FieldTypeEnum } from 'schemas/types';
import type { Money } from 'pesa';
import { parseNumericDraft } from 'src/components/POS/numericKeypad';
import type { POSItem } from 'src/components/POS/types';
import { getFrappeDoc } from 'src/frappe/documents';
import { fyo } from 'src/initFyo';
import { getErrorMessage } from 'src/utils';
import { safeParseFloat } from 'utils/index';
import type { POSPermissions } from './posSetup';

type QuantityField = 'quantity' | 'transfer_quantity';
// The rate is per transfer unit, as the quantity is.
export type POSRowField =
  | QuantityField
  | 'transfer_rate'
  | 'item_discount_amount'
  | 'item_discount_percent';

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
  return queueCartChange(sale, () =>
    addItemQuantity(sale, item, quantity, addition)
  );
}

/**
 * Sets a cart row's quantity as the cart shows it. Restores it when the POS
 * location cannot supply it or the server refuses it. The server picks
 * serial numbers again when they no longer match.
 */
export function setCartQuantity(row: SalesInvoiceItem, quantity: number) {
  return queueCartChange(getSale(row), () => writeCartQuantity(row, quantity));
}

/** Adds `step`, which may be negative, to a cart row's quantity; stepping below one unit does nothing. */
export function stepCartQuantity(row: SalesInvoiceItem, step: number) {
  return queueCartChange(getSale(row), () => stepQuantity(row, step));
}

/**
 * Sells a cart row from another batch, if the POS location has what the
 * item's rows from it then need. A preview meanwhile may pick serial
 * numbers, so a refused change gives them back too.
 */
export function setCartBatch(row: SalesInvoiceItem, batch: string) {
  return queueCartChange(getSale(row), () =>
    changeRow(row, ['batch', 'serial_number'], async () => {
      if (!batch) {
        throw new ValidationError(t`Please select a batch first`);
      }

      await row.set('batch', batch);
      // A return brings stock back.
      if (!row.isReturn) {
        const rows = getItemRows(getSale(row), row.item, batch);
        await validateStock(row.item as string, batch, rows);
      }
    })
  );
}

/** Sets a cart row's serial numbers, one per line; they must cover its quantity. */
export function setCartSerialNumbers(
  row: SalesInvoiceItem,
  serialNumbers: string
) {
  return queueCartChange(getSale(row), () =>
    changeRow(row, ['serial_number'], async () => {
      await row.set('serial_number', serialNumbers);
      validateSerialNumberCount(row);
    })
  );
}

const cartChanges = new WeakMap<SalesInvoice, Promise<unknown>>();

/** Resolves once the sale's cart changes are done. */
export async function whenCartSettled(sale: SalesInvoice) {
  await cartChanges.get(sale);
}

/** Runs `change` after the sale's earlier cart changes, so fast taps each read the cart the last one left. */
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

  // A new row sells in the item's stock unit.
  await validateStock(item.name, batch, [{ item: item.name, batch, quantity }]);
  return await appendRow(sale, item.name, quantity, batch);
}

async function writeCartQuantity(row: SalesInvoiceItem, quantity: number) {
  if (!quantity || (quantity < 0 && !row.isReturn)) {
    throw new ValidationError(t`Quantity must be greater than zero.`);
  }

  const field = getQuantityField();
  await changeRow(row, [field, 'quantity'], async () => {
    await writeQuantity(row, field, quantity);
    // A return brings stock back.
    if (!row.isReturn) {
      const rows = getItemRows(getSale(row), row.item, row.batch);
      await validateStock(row.item as string, row.batch, rows);
    }
  });
}

/**
 * Makes `edit` to the row and waits for the server to fill it. Any failure
 * sets `fields` back; the first as an edit, so the next preview sends it.
 * No preview runs until the edit passes or is undone, so none applies, say
 * by dropping a coupon, an edit its checks refuse.
 */
async function changeRow(
  row: SalesInvoiceItem,
  fields: string[],
  edit: () => Promise<unknown>
) {
  const previous = Object.fromEntries(
    fields.map((field) => [field, row[field] as DocValue])
  );
  const undo = async () => {
    await row.set(fields[0], previous[fields[0]] ?? null);
    Object.assign(row, previous);
  };
  const sale = getSale(row);
  await sale.holdPreviews(() => undoIfFailed(edit, undo));
  // The server refuses some values too, such as part of a whole-number unit.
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

async function stepQuantity(row: SalesInvoiceItem, step: number) {
  const quantity = getCartRowQuantity(row) + step;
  if (quantity > 0) {
    await writeCartQuantity(row, quantity);
  }
}

/** The row values a cashier types: the quantity the cart shows, the rate and any discount. */
export function getPOSRowNumberFields(withDiscount: boolean): POSRowField[] {
  const fields: POSRowField[] = [getQuantityField(), 'transfer_rate'];
  return withDiscount
    ? [...fields, 'item_discount_amount', 'item_discount_percent']
    : fields;
}

/**
 * A cart row's quantity as the cart shows it: in the transfer unit with UOM
 * conversions, and unsigned on a return.
 */
export function getCartRowQuantity(row: SalesInvoiceItem): number {
  return Math.abs(row[getQuantityField()] ?? 0);
}

/** Sells a cart row in another unit; its stock quantity, and so its serial numbers, follow on the server. */
export async function setCartUnit(row: SalesInvoiceItem, unit: string) {
  await row.set('transfer_unit', unit);
}

/** Sets a cart row value as the cashier edits it; only the quantity field the cart shows is editable. */
export async function setPOSRowValue(
  row: SalesInvoiceItem,
  field: POSRowField,
  value: number | Money
) {
  if (field === 'quantity' || field === 'transfer_quantity') {
    return await setCartQuantity(row, value as number);
  }

  validateRowValue(row, field, value);
  // The server discounts by the amount or the percentage, whichever was typed.
  await row.set(field, value);
}

/** Sets a cart row value to a number typed; the error to show, or '' once it is set. */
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

/** The server's limits on a row's rate and discounts, which it checks only at save. */
function validateRowValue(
  row: SalesInvoiceItem,
  field: POSRowField,
  value: number | Money
) {
  switch (field) {
    case 'transfer_rate':
      if ((value as Money).isNegative()) {
        throw new ValidationError(t`Item rate cannot be negative.`);
      }
      return;
    case 'item_discount_percent':
      if ((value as number) < 0 || (value as number) > 100) {
        throw new ValidationError(
          t`Item discount percent must be between 0 and 100.`
        );
      }
      return;
    case 'item_discount_amount':
      if (isOverDiscounted(row, value as Money)) {
        throw new ValidationError(
          t`Item discount amount cannot exceed the row amount.`
        );
      }
  }
}

/** A discount amount is at least zero and, once the amount is known, up to it. */
function isOverDiscounted(row: SalesInvoiceItem, discount: Money): boolean {
  const amount = row.amount;
  if (discount.isNegative()) {
    return true;
  }

  return !!amount && !amount.isZero() && discount.gt(amount.abs());
}

/** A cart row field's label, as the cart and its keypad show it. */
export function getPOSRowFieldLabel(
  row: SalesInvoiceItem,
  field: POSRowField
): string {
  if (field === 'transfer_quantity') {
    return t`Transfer Quantity`;
  }

  // The field's label, "Discount Percent", is long for a phone.
  if (field === 'item_discount_percent') {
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
    case 'quantity':
      return getQuantityField() !== 'quantity';
    case 'transfer_rate':
      return !permissions.canChangeRate;
    case 'item_discount_amount':
      return (
        !permissions.canEditDiscount || (row.item_discount_percent ?? 0) > 0
      );
    case 'item_discount_percent':
      return (
        !permissions.canEditDiscount || !row.item_discount_amount?.isZero()
      );
    default:
      return false;
  }
}

/** Each item's quantity in the cart, free items aside, as its rows show it. */
export function getQuantityByItem(sale: SalesInvoice): Record<string, number> {
  const quantities: Record<string, number> = {};
  for (const row of sale.items ?? []) {
    if (row.item && !row.is_free_item) {
      quantities[row.item] = safeParseFloat(
        (quantities[row.item] ?? 0) + getCartRowQuantity(row)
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
export function validateSerialNumberCount(row: SalesInvoiceItem) {
  const quantity = Math.abs(row.quantity ?? 0);
  const count = getSerialNumberCount(row);
  if (count !== quantity) {
    throw new ValidationError(
      t`Need ${quantity} Serial Numbers for Item ${row.item!}. You have provided ${count}`
    );
  }
}

/** The quantity field the cart shows and edits: the transfer quantity with UOM conversions. */
function getQuantityField(): QuantityField {
  return fyo.singles.InventorySettings?.enable_uom_conversions
    ? 'transfer_quantity'
    : 'quantity';
}

/** A stock quantity in the unit the cart row shows. */
function toCartQuantity(row: SalesInvoiceItem, stockQuantity: number): number {
  if (getQuantityField() === 'quantity') {
    return stockQuantity;
  }

  return stockQuantity / (row.unit_conversion_factor || 1);
}

/**
 * Sets the row's quantity in `field`. A transfer quantity's stock quantity
 * shows at once, for the stock check; the server derives it again, and signs
 * both as the sale takes them.
 */
async function writeQuantity(
  row: SalesInvoiceItem,
  field: QuantityField,
  quantity: number
) {
  await row.set(field, quantity);
  if (field === 'transfer_quantity') {
    row.quantity = row.transfer_quantity! * (row.unit_conversion_factor || 1);
  }
}

/** Checks the POS location has the stock that `rows` of the item, from `batch`, need. */
async function validateStock(
  item: string,
  batch: string | undefined,
  rows: ItemQuantity[]
) {
  const doc = (await getFrappeDoc(ModelNameEnum.Item, item)) as Item;
  if (doc.has_batch && !batch) {
    throw new ValidationError(t`Please select a batch first`);
  }

  if (doc.track_item) {
    await validatePOSStock(rows);
  }
}

function getSerialNumberCount(row: SalesInvoiceItem): number {
  return (row.serial_number ?? '')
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
      row.item === item && !row.is_free_item && (!batch || row.batch === batch)
  );
}

/** A new row of the item, set as a cashier picks it, so the server prices it and fills its details. */
async function appendRow(
  sale: SalesInvoice,
  item: string,
  quantity: number,
  batch?: string
): Promise<SalesInvoiceItem> {
  await sale.append('items', { batch });
  const row = sale.items!.at(-1)!;
  await row.set('item', item);
  await writeQuantity(row, getQuantityField(), quantity);
  return row;
}
