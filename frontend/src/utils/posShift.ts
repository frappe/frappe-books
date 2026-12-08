import type { POSClosingEntry } from 'models/inventory/Point of Sale/POSClosingEntry';
import { POSOpeningEntry } from 'models/inventory/Point of Sale/POSOpeningEntry';
import { ModelNameEnum, ModeOfPaymentType } from 'models/types';
import { getAllDocuments } from 'src/frappe/api';
import type { FrappeDoc } from 'src/frappe/document';
import { getFrappeDoc, newFrappeDoc } from 'src/frappe/documents';
import { t } from 'fyo';
import { ValidationError } from 'fyo/utils/errors';
import { call } from 'src/web/api';
import { computed, reactive, shallowRef } from 'vue';

const GET_OPEN_SHIFT =
  'frappe_books.frappe_books.doctype.books_pos_opening_entry.books_pos_opening_entry.get_open_shift';

/**
 * The open POS shift and the payment methods it counts, as of the last
 * `refresh`, and the drafts that open and close it. Cash methods are those
 * of the Cash type, as on the server: the counted drawer covers them all.
 */
export function usePOSShift() {
  const openShift = shallowRef<POSOpeningEntry>();
  const methodTypes = shallowRef<Record<string, ModeOfPaymentType>>({});
  const isLoaded = shallowRef(false);
  const cashMethods = computed(() =>
    Object.keys(methodTypes.value).filter(
      (name) => methodTypes.value[name] === 'Cash'
    )
  );

  // Updates are numbered as they start; one answered after a newer one applied is dropped.
  let started = 0;
  let applied = 0;

  async function refresh() {
    const update = ++started;
    const [name, methods] = await Promise.all([
      call<string | null>(GET_OPEN_SHIFT),
      getAllDocuments('Books Mode of Payment', {
        fields: ['name', 'type'],
      }),
    ]);
    const shift = name
      ? ((await getFrappeDoc(
          ModelNameEnum.POSOpeningEntry,
          name
        )) as POSOpeningEntry)
      : undefined;
    if (update < applied) {
      return;
    }

    applied = update;
    openShift.value = shift;
    methodTypes.value = Object.fromEntries(
      methods.map(({ name, type }) => [name, type as ModeOfPaymentType])
    );
    isLoaded.value = true;
  }

  return reactive({
    openShift: computed(() => openShift.value),
    isLoaded: computed(() => isLoaded.value),
    isOpen: computed(() => !!openShift.value),
    openedAt: computed(() => openShift.value?.period_start_date),
    methodTypes: computed(() => methodTypes.value),
    cashMethods,
    refresh,
    /** A draft that opens a shift; its preview lists the cash denominations and payment methods. */
    newOpening: () => newDraft<POSOpeningEntry>(ModelNameEnum.POSOpeningEntry),
    /** A draft that closes the open shift; its preview starts the count from the opening one. The count takes the methods as they are now. */
    async newClosing() {
      await refresh();
      if (!openShift.value) {
        throw new ValidationError(t`The shift is already closed.`);
      }

      // Without its preview, a closing has no expected amounts to count against.
      // It names the shift found, so a shift opened elsewhere since is not closed.
      const draft = newFrappeDoc(ModelNameEnum.POSClosingEntry, {
        pos_opening_entry: openShift.value.name,
      }) as POSClosingEntry;
      await draft.preview();
      return draft;
    },
    /** Saves and submits a draft, which opens or closes the shift. */
    async submit(draft: POSOpeningEntry | POSClosingEntry) {
      await draft.sync();
      await draft.submit();
      applied = ++started;
      openShift.value = draft instanceof POSOpeningEntry ? draft : undefined;
      // Another session may have opened a shift meanwhile. Not awaited, so the
      // close dialog goes at once; the close stands if this fails.
      if (!openShift.value) {
        void refresh().catch(() => undefined);
      }
    },
    /** Whether the drawer count covers a method's amount: there are denominations, and it is a cash method. */
    isCounted(cash: unknown[], method?: string): boolean {
      return cash.length > 0 && cashMethods.value.includes(method ?? '');
    },
  });
}

export type POSShift = ReturnType<typeof usePOSShift>;

/** A new draft, as its preview fills it; a failed preview shows as a toast. */
async function newDraft<T extends FrappeDoc>(schemaName: string): Promise<T> {
  const draft = newFrappeDoc(schemaName) as T;
  await draft.startPreview();
  return draft;
}
