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
      <template v-if="field">
        <NumericKeypad
          ref="keypad"
          v-model="draft"
          :label="title"
          :error="error"
          :disabled="saving"
          @submit="save"
          @cancel="field = null"
        />
        <div class="flex gap-2">
          <FrappeButton
            class="flex-1"
            size="lg"
            :label="t`Cancel`"
            :disabled="saving"
            @click="field = null"
          />
          <FrappeButton
            class="flex-1"
            size="lg"
            variant="solid"
            :label="t`Save`"
            :loading="saving"
            @click="save"
          />
        </div>
      </template>

      <template v-else>
        <div class="-mx-2 flex flex-col">
          <FrappeItemListRow
            v-for="rowField in fields"
            :key="rowField"
            as="button"
            type="button"
            size="lg"
            class="text-start"
            :disabled="isReadOnly(rowField)"
            @click="edit(rowField)"
          >
            <span class="block truncate text-ink-gray-8">
              {{ getPOSRowFieldLabel(row, rowField) }}
            </span>
            <template #suffix>
              <span class="tabular-nums text-ink-gray-7" dir="ltr">
                {{ formatValue(rowField) }}
              </span>
              <span
                v-if="!isReadOnly(rowField)"
                class="lucide-chevron-right rtl-rotate-180 size-4 text-ink-gray-5"
                aria-hidden="true"
              />
            </template>
          </FrappeItemListRow>
          <FrappeItemListRow v-if="row.batch_no" size="lg">
            <span class="block truncate text-ink-gray-8">{{ t`Batch` }}</span>
            <template #suffix>
              <span class="text-ink-gray-7">{{ row.batch_no }}</span>
            </template>
          </FrappeItemListRow>
          <FrappeItemListRow v-if="row.batch_no" size="lg">
            <span class="block truncate text-ink-gray-8">
              {{ t`Qty in Batch` }}
            </span>
            <template #suffix>
              <span class="tabular-nums text-ink-gray-7">
                {{ batchQuantity }}
              </span>
            </template>
          </FrappeItemListRow>
        </div>

        <FrappeSelect
          v-if="units.length > 1"
          size="lg"
          :label="t`Transfer Unit`"
          :options="units"
          :model-value="row.uom ?? null"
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
      </template>
    </div>
  </FrappeBottomSheet>
</template>

<script setup lang="ts">
import { t } from 'fyo';
import {
  BottomSheet as FrappeBottomSheet,
  Button as FrappeButton,
  ItemListRow as FrappeItemListRow,
  Select as FrappeSelect,
  Textarea as FrappeTextarea,
} from 'frappe-ui';
import type { SalesInvoiceItem } from 'models/invoices/InvoiceItem';
import { FieldTypeEnum } from 'schemas/types';
import NumericKeypad from 'src/components/POS/NumericKeypad.vue';
import { fyo } from 'src/initFyo';
import { getPOSRowItem, POSRowItem } from 'src/utils/pos';
import {
  getPOSRowFieldLabel,
  getPOSRowKeypadFields,
  isPOSRowFieldReadOnly,
  POSRowField,
  removeFromCart,
  setCartSerialNumbers,
  setCartUnit,
  setPOSRowDraft,
} from 'src/utils/posCart';
import { reportCartError } from 'src/utils/posErrors';
import { posPermissionsKey } from 'src/utils/posSetup';
import { usePOSBatchQuantity } from 'src/utils/usePOSBatchQuantity';
import {
  computed,
  inject,
  nextTick,
  ref,
  useTemplateRef,
  watch,
  type Ref,
} from 'vue';

/** Edits a cart line: a tap on a value opens the keypad in the sheet. */
const props = defineProps<{ row: SalesInvoiceItem | null }>();
const emit = defineEmits<{ close: [] }>();
const batchQuantity = usePOSBatchQuantity(() => props.row);

const isDiscountingEnabled = inject('isDiscountingEnabled') as Ref<boolean>;
const permissions = inject(posPermissionsKey)!;
const keypad = useTemplateRef<InstanceType<typeof NumericKeypad>>('keypad');

const item = ref<POSRowItem>({
  hasBatch: false,
  hasSerialNumber: false,
  units: [],
});
const field = ref<POSRowField | null>(null);
const draft = ref('');
const error = ref('');
const saving = ref(false);
const serialNumbers = ref('');

const fields = computed(() =>
  getPOSRowKeypadFields(isDiscountingEnabled.value)
);
const isLocked = computed(
  () => !!props.row?.is_free_item || !!props.row?.parentdoc?.isSubmitted
);
const units = computed(() =>
  fyo.isFeatureOn('enable_uom_conversions') ? item.value.units : []
);
const title = computed(() => {
  const row = props.row;
  if (!row) {
    return '';
  }

  return field.value
    ? getPOSRowFieldLabel(row, field.value)
    : row.item_name || row.item_code || '';
});

watch(
  () => props.row,
  async (row) => {
    field.value = null;
    serialNumbers.value = String(row?.serial_no ?? '');
    item.value = await getPOSRowItem(row?.item_code);
  },
  { immediate: true }
);

function isReadOnly(rowField: POSRowField): boolean {
  return isPOSRowFieldReadOnly(props.row!, rowField, permissions.value);
}

function formatValue(rowField: POSRowField): string {
  const row = props.row!;
  const value = row[rowField];
  if (row.fieldMap[rowField]?.fieldtype === FieldTypeEnum.Currency) {
    return fyo.format(value, 'Currency');
  }

  if (rowField === 'discount_percentage') {
    return `${value ?? 0}%`;
  }

  return String(Math.abs((value as number) ?? 0));
}

async function edit(rowField: POSRowField) {
  field.value = rowField;
  draft.value = props.row![rowField]?.toString() ?? '';
  error.value = '';
  await nextTick();
  await keypad.value?.begin();
}

async function save() {
  if (saving.value) {
    return;
  }

  saving.value = true;
  try {
    error.value = await setPOSRowDraft(props.row!, field.value!, draft.value);
  } finally {
    saving.value = false;
  }

  if (error.value) {
    keypad.value?.focusInput();
    return;
  }

  field.value = null;
}

async function setUnit(unit?: string | number | null) {
  if (typeof unit === 'string') {
    await setCartUnit(props.row!, unit).catch(reportCartError);
  }
}

/** Closes the sheet; serial numbers typed meanwhile are set as it closes. */
async function close() {
  const row = props.row;
  emit('close');
  if (row && serialNumbers.value && serialNumbers.value !== row.serial_no) {
    await setCartSerialNumbers(row, serialNumbers.value).catch(reportCartError);
  }
}

async function remove(row: SalesInvoiceItem) {
  emit('close');
  await removeFromCart(row).catch(reportCartError);
}
</script>
