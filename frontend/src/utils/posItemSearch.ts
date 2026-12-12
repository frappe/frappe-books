import { ItemQtyMap, POSItem } from 'src/components/POS/types';
import { getList } from 'src/frappe/api';
import { fuzzyMatch } from 'src/utils';
import { POS_ITEM_FIELDS, toPOSItem } from 'src/utils/pos';
import { call } from 'src/web/api';

type POSItemSearchRecord = Pick<POSItem, 'name' | 'barcodes'> &
  Partial<Pick<POSItem, 'itemName'>>;

/** A scanned item and the quantity to add: one, or a scale barcode's weight in the stock unit. */
type ScannedItem<T> = { item: T; quantity: number; isStockQuantity: boolean };

/** What the server finds for a code; empty when no item has it. */
type BarcodeScan = {
  item_code?: string;
  qty?: number;
  is_stock_quantity?: 0 | 1;
};

type POSItemSearchMatch = {
  distance: number;
  isMatch: boolean;
};

const SCAN_BARCODE = 'frappe_books.inventory.barcodes.scan_barcode';

/** The item a scanned or typed code names among all items, whatever a list shows, as the server reads the code. */
export async function getScannedItem(
  code: string,
  itemQtyMap: ItemQtyMap = {}
): Promise<ScannedItem<POSItem> | undefined> {
  const scannedCode = code.trim();
  if (!scannedCode) {
    return;
  }

  const scan = await call<BarcodeScan>(SCAN_BARCODE, { code: scannedCode });
  if (!scan.item_code) {
    return;
  }

  const [item] = await getList('Books Item', {
    fields: POS_ITEM_FIELDS,
    filters: [['name', '=', scan.item_code]],
    limit: 1,
  });
  if (!item) {
    return;
  }

  return {
    item: toPOSItem(item, itemQtyMap),
    quantity: scan.qty ?? 1,
    isStockQuantity: !!scan.is_stock_quantity,
  };
}

export function filterPOSItems<T extends POSItemSearchRecord>(
  items: T[],
  searchTerm: string | null | undefined
): T[] {
  const normalizedSearchTerm = searchTerm?.trim() ?? '';
  if (!normalizedSearchTerm) {
    return items;
  }

  return items
    .map((item) => ({ item, match: getBestMatch(item, normalizedSearchTerm) }))
    .filter(({ match }) => match.isMatch)
    .sort((a, b) => a.match.distance - b.match.distance)
    .map(({ item }) => item);
}

function getBestMatch(
  item: POSItemSearchRecord,
  searchTerm: string
): POSItemSearchMatch {
  return getSearchValues(item).reduce<POSItemSearchMatch>(
    (bestMatch, value) => {
      const match = fuzzyMatch(searchTerm, value);
      return match.isMatch && match.distance < bestMatch.distance
        ? match
        : bestMatch;
    },
    { isMatch: false, distance: Number.MAX_SAFE_INTEGER }
  );
}

function getSearchValues(item: POSItemSearchRecord): string[] {
  return [item.name, item.itemName, ...item.barcodes].filter(
    (value): value is string => typeof value === 'string' && !!value
  );
}
