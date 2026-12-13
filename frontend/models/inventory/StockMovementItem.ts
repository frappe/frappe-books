import type { FiltersMap, HiddenMap } from 'fyo/model/types';
import { FrappeDoc } from 'src/frappe/document';
import { getStockRowHiddenMap, getTransferUnitFilter } from './stockRows';

/** A Books Stock Movement row. The server fills its units, rate and locations, again after each edit they follow. */
export class StockMovementItem extends FrappeDoc {
  static override presentation = {
    label: 'Stock Movement Item',
    fields: { transfer_unit: { create: false } },
    // A phone row closes on its amount, not its rate.
    mobileAmountFields: ['amount'],
    quickEditFields: [
      'item',
      'from_location',
      'to_location',
      'transfer_quantity',
      'transfer_unit',
      'batch',
      'serial_number',
      'quantity',
      'unit',
      'unit_conversion_factor',
      'rate',
      'amount',
    ],
  };
  override hidden: HiddenMap = getStockRowHiddenMap(this);

  static filters: FiltersMap = {
    item: () => [['track_item', '=', 1]],
    transfer_unit: getTransferUnitFilter,
    batch: (doc) => [['item', '=', doc.item]],
  };

  static createFilters: FiltersMap = {
    item: () => [
      ['track_item', '=', 1],
      ['item_type', '=', 'Product'],
    ],
  };
}
