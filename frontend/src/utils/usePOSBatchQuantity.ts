import { getPOSBatchQuantity } from 'models/inventory/posStock';
import type { SalesInvoiceItem } from 'models/invoices/InvoiceItem';
import { ref, watch, type Ref } from 'vue';

/**
 * Stock of the row's batch at the POS location. A POS row gets its batch
 * before its item, so it is read again as either changes; only the latest
 * read shows.
 */
export function usePOSBatchQuantity(
  getRow: () => SalesInvoiceItem | null
): Ref<number> {
  const quantity = ref(0);
  watch(
    [() => getRow()?.item_code, () => getRow()?.batch_no],
    async ([item, batch], _previous, onCleanup) => {
      let isLatest = true;
      onCleanup(() => (isLatest = false));
      const batchQuantity = await getPOSBatchQuantity(item, batch);
      if (isLatest) {
        quantity.value = batchQuantity;
      }
    },
    { immediate: true }
  );
  return quantity;
}
