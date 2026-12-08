import type { SalesInvoice } from 'models/invoices/SalesInvoice';
import { askDocMethod } from 'src/frappe/api';

/** How much more of an item, or batch, a sale's rows together need than where it ships from holds. */
export type StockShortfall = {
  item_code: string;
  batch_no: string | null;
  required: number;
  available: number;
  shortfall: number;
  message: string;
};

/** The sale's stock shortfalls as edited, which the server works out as a save would. */
export async function getStockShortfalls(
  sale: SalesInvoice
): Promise<StockShortfall[]> {
  const document = sale.getMethodDocument();
  return await askDocMethod<StockShortfall[]>('get_stock_shortfalls', document);
}
