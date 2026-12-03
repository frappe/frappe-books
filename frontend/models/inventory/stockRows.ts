import type { Feature } from 'fyo/utils/features';
import type { FrappeDoc } from 'src/frappe/document';
import type { HiddenMap } from 'fyo/model/types';
import type { Filter } from 'src/frappe/api';
import { getItemUnits } from './units';

/** The field a stock row keeps its quantity in the stock unit in: ERPNext's. */
export type StockQtyField = 'stock_qty' | 'transfer_qty';

/** Stock row fields of the inventory features turned off. */
export function getStockRowHiddenMap(
  doc: FrappeDoc,
  stockQtyField: StockQtyField
): HiddenMap {
  const isOff = (feature: Feature) => () => !doc.fyo.isFeatureOn(feature);
  return {
    batch_no: isOff('enable_batches'),
    serial_no: isOff('enable_serial_number'),
    uom: isOff('enable_uom_conversions'),
    [stockQtyField]: isOff('enable_uom_conversions'),
    conversion_factor: isOff('enable_uom_conversions'),
  };
}

/** The units a row can move its item in: the stock unit and the item's conversions. */
export async function getTransferUnitFilter(doc: FrappeDoc): Promise<Filter[]> {
  const { unit, factors } = await getItemUnits(doc.item_code as string);
  const units = [unit, ...Object.keys(factors)];
  return [['name', 'in', units.filter(Boolean)]];
}
