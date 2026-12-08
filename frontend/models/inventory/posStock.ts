import { ItemQtyMap } from 'src/components/POS/types';
import {
  getBatchQuantity,
  getStockLocation,
  getStockQuantities,
} from './availability';

/** The location a POS sale ships from, as the server picks it. */
export async function getPOSInventory(): Promise<string | undefined> {
  return await getStockLocation('Books Sales Invoice', true);
}

/** Stock of each item, and of each of its batches, at the POS location. */
export async function getItemQtyMap(): Promise<ItemQtyMap> {
  const rows = await getStockQuantities(await getPOSInventory());
  const itemQtyMap: ItemQtyMap = {};
  for (const { item_code, batch_no, actual_qty } of rows) {
    itemQtyMap[item_code] ??= { availableQty: 0 };
    itemQtyMap[item_code].availableQty += actual_qty;
    if (batch_no) {
      itemQtyMap[item_code][batch_no] = actual_qty;
    }
  }

  return itemQtyMap;
}

export async function getPOSBatchQuantity(
  item?: string,
  batch?: string
): Promise<number> {
  if (!item || !batch) {
    return 0;
  }

  const inventory = await getPOSInventory();
  return inventory ? await getBatchQuantity(item, batch, inventory) : 0;
}
