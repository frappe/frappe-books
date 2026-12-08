import { call } from 'src/web/api';

const AVAILABILITY = 'frappe_books.inventory.availability';

/** Stock of an item, or of one of its batches, as the server sums its ledger. */
export type StockQuantity = {
  item_code: string;
  batch_no?: string | null;
  actual_qty: number;
};

/** Where an invoice of the doctype moves its stock, as its stock transfer would. */
export async function getStockLocation(
  doctype: string,
  isPOS = false
): Promise<string | undefined> {
  const location = await call<string | null>(
    `${AVAILABILITY}.get_stock_location`,
    { doctype, is_pos: isPOS }
  );
  return location ?? undefined;
}

/** The stock of each item, or of the `items`, and of each batch, at the location when given, that the cashier may read. */
export async function getStockQuantities(
  location?: string,
  items?: string[]
): Promise<StockQuantity[]> {
  return await call<StockQuantity[]>(`${AVAILABILITY}.get_stock_quantities`, {
    location,
    items,
  });
}

/** The stock of each of an item's batches at the location, as the server sums its ledger; none without an item. */
export async function getBatchQuantities(
  item: string | undefined,
  location?: string
): Promise<StockQuantity[]> {
  if (!item) {
    return [];
  }

  const rows = await getStockQuantities(location, [item]);
  return rows.filter((row) => row.batch_no);
}

/** The stock of an item's batch at the location. */
export async function getBatchQuantity(
  item: string,
  batch: string,
  location?: string
): Promise<number> {
  const rows = await getBatchQuantities(item, location);
  return rows.find((row) => row.batch_no === batch)?.actual_qty ?? 0;
}
