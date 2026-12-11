<template>
  <FrappeBottomSheet
    :open="!!row"
    :title="title"
    @update:open="(open: boolean) => !open && close()"
  >
    <div
      v-if="row"
      class="flex flex-col gap-4 px-4 pb-[max(env(safe-area-inset-bottom),1rem)]"
    >
      <div class="flex flex-col gap-3">
        <FrappeFormControl
          v-for="rowField in fields"
          :key="rowField"
          v-model="drafts[rowField]"
          size="lg"
          :label="getPOSRowFieldLabel(row, rowField)"
          :error="errors[rowField]"
          :disabled="isReadOnly(rowField)"
          inputmode="decimal"
          enterkeyhint="done"
          @focus="selectValue"
          @change="save(rowField)"
        />
      </div>
      <dl v-if="row.batch" class="flex flex-col gap-2 text-p-base">
        <div class="flex justify-between gap-4">
          <dt class="text-ink-gray-6">{{ t`Batch` }}</dt>
          <dd class="text-ink-gray-8">{{ row.batch }}</dd>
        </div>
        <div class="flex justify-between gap-4">
          <dt class="text-ink-gray-6">{{ t`Qty in Batch` }}</dt>
          <dd class="tabular-nums text-ink-gray-8">{{ batchQuantity }}</dd>
        </div>
      </dl>

      <FrappeSelect
        v-if="units.length > 1"
        size="lg"
        :label="t`Transfer Unit`"
        :options="units"
        :model-value="row.transfer_unit ?? null"
        :disabled="isLocked"
        @update:model-value="setUnit"
      />
      <FrappeTextarea
        v-if="item.hasSerialNumber"
        v-model="serialNumbers"
        size="lg"
        :rows="3"
        :label="t`Serial Number`"
        :description="t`One per line.`"
        :disabled="isLocked"
      />

      <div
        class="flex justify-between gap-4 text-lg-semibold tabular-nums text-ink-gray-8"
      >
        <span>{{ t`Amount` }}</span>
        <span dir="ltr">{{ fyo.format(row.amount ?? 0, 'Currency') }}</span>
      </div>
      <div class="flex gap-2">
        <FrappeButton
          size="lg"
          theme="red"
          variant="ghost"
          icon-left="lucide-trash-2"
          :label="t`Remove`"
          @click="remove(row)"
        />
        <FrappeButton
          class="flex-1"
          size="lg"
          variant="solid"
          :label="t`Done`"
          @click="close"
        />
      </div>
    </div>
  </FrappeBottomSheet>
</template>

<script setup lang="ts">
import { t } from 'fyo';
import {
  BottomSheet as FrappeBottomSheet,
  Button as FrappeButton,
  FormControl as FrappeFormControl,
  Select as FrappeSelect,
  Textarea as FrappeTextarea,
} from 'frappe-ui';
import type { SalesInvoiceItem } from 'models/invoices/InvoiceItem';
import { fyo } from 'src/initFyo';
import { getPOSRowItem, POSRowItem } from 'src/utils/pos';
import {
  getPOSRowFieldLabel,
  getPOSRowNumberFields,
  isPOSRowFieldReadOnly,
  POSRowField,
  setCartSerialNumbers,
  setCartUnit,
  setPOSRowDraft,
} from 'src/utils/posCart';
import { POS_ITEM_TOAST_ID } from 'src/components/POS/types';
import { getErrorMessage } from 'src/utils';
import { showToast } from 'src/utils/interactive';
import { posPermissionsKey } from 'src/utils/posSetup';
import { usePOSBatchQuantity } from 'src/utils/usePOSBatchQuantity';
import { computed, inject, ref, watch, type Ref } from 'vue';

/** Edits a cart line; its numbers use the phone's own number keyboard. */
const props = defineProps<{ row: SalesInvoiceItem | null }>();
const emit = defineEmits<{ close: [] }>();
const batchQuantity = usePOSBatchQuantity(() => props.row);

const isDiscountingEnabled = inject('isDiscountingEnabled') as Ref<boolean>;
const permissions = inject(posPermissionsKey)!;

const item = ref<POSRowItem>({
  hasBatch: false,
  hasSerialNumber: false,
  units: [],
});
const drafts = ref<Partial<Record<POSRowField, string>>>({});
const errors = ref<Partial<Record<POSRowField, string>>>({});
const serialNumbers = ref('');

const fields = computed(() =>
  getPOSRowNumberFields(isDiscountingEnabled.value)
);
const isLocked = computed(
  () => !!props.row?.is_free_item || !!props.row?.parentdoc?.isSubmitted
);
const units = computed(() =>
  fyo.singles.InventorySettings?.enable_uom_conversions ? item.value.units : []
);
const title = computed(() => props.row?.item ?? '');

watch(
  () => props.row,
  async (row) => {
    errors.value = {};
    fillDrafts();
    serialNumbers.value = String(row?.serial_number ?? '');
    item.value = await getPOSRowItem(row?.item);
  },
  { immediate: true }
);

/** Shows each value as the row holds it; one value can change another. */
function fillDrafts() {
  const row = props.row;
  drafts.value = Object.fromEntries(
    fields.value.map((rowField) => [rowField, getDraft(row, rowField)])
  );
}

function getDraft(row: SalesInvoiceItem | null, rowField: POSRowField) {
  const value = row?.[rowField];
  if (typeof value === 'number') {
    // A return holds a negative quantity; the cart shows it unsigned.
    return String(Math.abs(value));
  }

  return value?.toString() ?? '';
}

function isReadOnly(rowField: POSRowField): boolean {
  return isPOSRowFieldReadOnly(props.row!, rowField, permissions.value);
}

function selectValue(event: FocusEvent) {
  (event.target as HTMLInputElement).select();
}

async function save(rowField: POSRowField) {
  const draft = drafts.value[rowField] ?? '';
  if (draft === getDraft(props.row, rowField)) {
    errors.value[rowField] = '';
    return;
  }

  errors.value[rowField] = await setPOSRowDraft(props.row!, rowField, draft);
  if (!errors.value[rowField]) {
    fillDrafts();
  }
}

async function setUnit(unit?: string | number | null) {
  if (typeof unit === 'string') {
    await setCartUnit(props.row!, unit).catch(reportCartError);
    fillDrafts();
  }
}

/** Closes the sheet; serial numbers typed meanwhile are set as it closes. */
async function close() {
  const row = props.row;
  emit('close');
  if (row && serialNumbers.value && serialNumbers.value !== row.serial_number) {
    await setCartSerialNumbers(row, serialNumbers.value).catch(reportCartError);
  }
}

async function remove(row: SalesInvoiceItem) {
  emit('close');
  await row.parentdoc?.remove('items', row.idx as number);
}

function reportCartError(error: unknown) {
  showToast({
    id: POS_ITEM_TOAST_ID,
    type: 'error',
    message: getErrorMessage(error as Error),
  });
}
</script>
