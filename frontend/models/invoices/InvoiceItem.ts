import { Fyo } from 'fyo';
import type { DocValue, DocValueMap } from 'fyo/core/types';
import {
  CurrenciesMap,
  FiltersMap,
  HiddenMap,
  RequiredMap,
  ValidationMap,
} from 'fyo/model/types';
import { ValidationError } from 'fyo/utils/errors';
import {
  getBatchQuantity,
  getStockLocation,
  getStockQuantities,
} from 'models/inventory/availability';
import { getTransferUnitFilter } from 'models/inventory/stockRows';
import { validateTransferUnit } from 'models/inventory/units';
import { isHsnCodeHidden } from 'models/regionalModels/in/hsnCode';
import type { Money } from 'pesa';
import type { Field, Schema } from 'schemas/types';
import { FrappeDoc, type FrappeValueOptions } from 'src/frappe/document';
import { withoutCreate } from 'src/frappe/schema';
import type { Invoice } from './Invoice';
import { setCurrencies } from './Invoice';

/** What a row's price came from: the user or a pricing rule, which the server sets. */
const PRICING_STATE = [
  'is_manual_rate',
  'set_item_discount_amount',
  'pricing_rule',
];

/**
 * An invoice or quote row. The server fills its item details, units, price,
 * amounts and the sign of a return's quantity, again after each edit they
 * follow.
 */
export class InvoiceItem extends FrappeDoc {
  static override presentation = {
    label: 'Invoice Item',
    quickEditFields: [
      'item',
      'account',
      'description',
      'hsn_code',
      'tax',
      'transfer_rate',
      'transfer_quantity',
      'transfer_unit',
      'batch',
      'serial_number',
      'quantity',
      'unit',
      'unit_conversion_factor',
      'amount',
      'set_item_discount_amount',
      'item_discount_amount',
      'item_discount_percent',
      'item_discounted_total',
      'item_taxed_total',
    ],
    tableFields: ['item', 'tax', 'qty', 'transfer_rate', 'amount'],
    fields: {
      ...withoutCreate(['transfer_unit', 'unit', 'account']),
      // The server computes it from the rate; an edit here sets the rate instead.
      transfer_rate: { readOnly: false },
    },
    // Without `qty`: the server sets it from the quantity.
    fileFields: [
      'item',
      'item_code',
      'description',
      'rate',
      'transfer_unit',
      'transfer_quantity',
      'unit',
      'batch',
      'serial_number',
      'quantity',
      'unit_conversion_factor',
      'account',
      'tax',
      'amount',
      'set_item_discount_amount',
      'item_discount_amount',
      'item_discount_percent',
      'item_discounted_total',
      'item_taxed_total',
      'hsn_code',
      'stock_not_transferred',
      'is_manual_rate',
    ],
  };
  parentdoc?: Invoice;
  item?: string;
  rate?: Money;
  transfer_rate?: Money;
  amount?: Money;
  tax?: string;
  qty?: number;
  quantity?: number;
  transfer_quantity?: number;
  unit?: string;
  transfer_unit?: string;
  unit_conversion_factor?: number;
  batch?: string;
  serial_number?: string;
  set_item_discount_amount?: boolean;
  item_discount_amount?: Money;
  item_discount_percent?: number;
  is_manual_rate?: boolean;
  is_free_item?: boolean;
  pricing_rule?: string;

  getCurrencies: CurrenciesMap = {};

  constructor(schema: Schema, data: DocValueMap, fyo: Fyo) {
    super(schema, data, fyo);
    setCurrencies(this, () => this.parentdoc?.documentCurrency ?? '');
  }

  get isSales(): boolean {
    return !!this.parentdoc?.isSales;
  }

  get isReturn(): boolean {
    return !!this.parentdoc?.isReturn;
  }

  /** A cleared tax goes empty, not null, as the server fills a missing one from the item. */
  override _getFrappeValue(field: Field, options: FrappeValueOptions) {
    if (field.fieldname === 'tax' && this.tax === '') {
      return '';
    }

    return super._getFrappeValue(field, options);
  }

  /** Previews send these back, as the server prices the row again by them. */
  override applyPreview(previewed: DocValueMap) {
    super.applyPreview(previewed);
    for (const fieldname of PRICING_STATE) {
      this._serverFilled.delete(fieldname);
    }
  }

  // The rate per transfer unit is the rate the server requires, as the row shows it.
  required: RequiredMap = { transfer_rate: () => true };

  // Fields of features turned off in the settings, and the rate per stock unit,
  // which the row shows per transfer unit. The DocType's depends_on hides the rest.
  hidden: HiddenMap = {
    rate: () => true,
    hsn_code: () => isHsnCodeHidden(this.fyo),
    item_discounted_total: () => !this.enableDiscounting,
    set_item_discount_amount: () => !this.enableDiscounting,
    item_discount_amount: () => !this.enableDiscounting,
    item_discount_percent: () => !this.enableDiscounting,
    batch: () => !this.fyo.singles.InventorySettings?.enable_batches,
    serial_number: () =>
      !this.fyo.singles.InventorySettings?.enable_serial_number,
    transfer_unit: () => !this.enableUomConversions,
    transfer_quantity: () => !this.enableUomConversions,
    unit_conversion_factor: () => !this.enableUomConversions,
  };

  get enableDiscounting(): boolean {
    return !!this.fyo.singles.AccountingSettings?.enable_discounting;
  }

  get enableUomConversions(): boolean {
    return !!this.fyo.singles.InventorySettings?.enable_uom_conversions;
  }

  // The server checks these too; mirrored to show the message at the field.
  validations: ValidationMap = {
    transfer_unit: async (value: DocValue) =>
      await validateTransferUnit(
        { item: this.item, unit: this.unit },
        value as string
      ),
    qty: async (value: DocValue) => {
      if (this.batch) {
        // Qty is in the transfer unit; the batch holds stock units.
        const quantity = (value as number) * (this.unit_conversion_factor || 1);
        await this.validateBatchQuantity(this.batch, quantity);
      }
    },
    batch: async (value: DocValue) => {
      if (value) {
        await this.validateBatchQuantity(value as string, this.quantity ?? 0);
      }
    },
  };

  /** Stock location a sale ships from, as the server picks it. */
  async getStockLocation(): Promise<string | undefined> {
    const invoice = this.parentdoc;
    if (!invoice) {
      return undefined;
    }

    return await getStockLocation(invoice.doctype, !!invoice.is_pos);
  }

  async validateBatchQuantity(batch: string, quantity: number) {
    if (
      !this.item ||
      !this.isSales ||
      this.isReturn ||
      !this.fyo.singles.InventorySettings?.enable_batches
    ) {
      return;
    }

    const location = await this.getStockLocation();
    const available = await getBatchQuantity(this.item, batch, location);
    if (quantity > available) {
      throw new ValidationError(
        this.fyo
          .t`Batch ${batch} only has ${available} quantity available but ${quantity} is required`
      );
    }
  }

  // Items, batches and units are Frappe-backed and filter by Frappe fieldnames.
  static override filters: FiltersMap = {
    item: (doc: FrappeDoc) => [
      ['item_usage', 'not in', [doc.isSales ? 'Purchases' : 'Sales']],
    ],
    batch: async (doc: FrappeDoc) => {
      const item = doc.item as string;
      if (!doc.isSales || doc.isReturn) {
        return [['item', '=', item]];
      }

      const location = await (doc as InvoiceItem).getStockLocation();
      const rows = await getStockQuantities(location, [item]);
      const batches = rows
        .filter((row) => row.batch && row.quantity > 0)
        .map((row) => row.batch as string);
      return [['name', 'in', batches]];
    },
    transfer_unit: getTransferUnitFilter,
  };

  static override createFilters: FiltersMap = {
    item: (doc: FrappeDoc) => [
      ['item_usage', '=', doc.isSales ? 'Sales' : 'Purchases'],
    ],
    // A new batch is of the row's item, not one of the batches in stock.
    batch: (doc: FrappeDoc) => [['item', '=', doc.item]],
  };
}

export class SalesInvoiceItem extends InvoiceItem {
  static override presentation = {
    ...InvoiceItem.presentation,
    label: 'Sales Invoice Item',
  };
}

export class PurchaseInvoiceItem extends InvoiceItem {
  static override presentation = {
    ...InvoiceItem.presentation,
    label: 'Purchase Invoice Item',
  };
}

export class SalesQuoteItem extends InvoiceItem {
  static override presentation = {
    ...InvoiceItem.presentation,
    label: 'Sales Quote Item',
    quickEditFields: InvoiceItem.presentation.quickEditFields.filter(
      (fieldname) => fieldname !== 'serial_number'
    ),
    fileFields: InvoiceItem.presentation.fileFields.filter(
      (fieldname) => fieldname !== 'serial_number'
    ),
  };
}
