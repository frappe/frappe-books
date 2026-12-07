<template>
  <div class="flex flex-1 flex-col bg-surface-base">
    <PageHeader :title="title">
      <template v-if="menuOptions.length" #mobile>
        <FrappeDropdown :options="menuOptions" align="end">
          <FrappeButton
            variant="ghost"
            size="md"
            icon="lucide-ellipsis"
            :label="t`More actions`"
          />
        </FrappeDropdown>
      </template>
    </PageHeader>

    <div class="flex items-center justify-between gap-2 px-4 pt-3">
      <span class="text-sm text-ink-gray-5">{{ doc.schema.label }}</span>
      <StatusPill :doc="doc" />
    </div>

    <div
      v-if="tabOptions.length > 1"
      ref="tabBar"
      class="sticky top-0 z-10 mt-1 flex items-center overflow-x-auto border-b border-outline-gray-1 bg-surface-base px-4 py-2 [scrollbar-width:none]"
    >
      <!-- md is the largest TabButtons size (frappe/frappe-ui#1221). -->
      <FrappeTabButtons
        :model-value="activeTab"
        :options="tabOptions"
        size="md"
        @update:model-value="(tab) => $emit('update:activeTab', String(tab))"
      >
        <template #suffix="{ button }">
          <span
            v-if="errorTabs.has(String(button.value))"
            class="size-1.5 rounded-full bg-surface-red-7"
            :aria-label="t`Has errors`"
          />
        </template>
      </FrappeTabButtons>
    </div>

    <FrappeAlert
      v-if="missingLabels"
      class="mx-4 mt-3"
      theme="red"
      :title="t`Value missing for ${missingLabels}`"
      :primary-action="{ label: t`Show`, onClick: () => showFirstError() }"
    />

    <FrappeAlert
      v-if="doc.previewError && !failedSection"
      class="mx-4 mt-3"
      theme="red"
      :title="t`Not saved`"
      :description="doc.previewError"
    />

    <template
      v-for="([section, fields], index) of activeSections"
      :key="activeTab + section"
    >
      <!-- A failed preview shows above the section whose rows it failed on. -->
      <FrappeAlert
        v-if="doc.previewError && section === failedSection"
        class="mx-4 mt-3"
        theme="red"
        :title="t`Not saved`"
        :description="doc.previewError"
      />
      <MobileFormSection
        :title="section"
        :description="doc.getSectionDescription(section)"
        :open="doc.isSectionOpen(section)"
        :fields="fields"
        :doc="doc"
        :errors="errors"
        @value-change="(field, value) => $emit('value-change', field, value)"
        @row-change="
          (field, value, parentfield) =>
            $emit('row-change', field, value, parentfield)
        "
        @editrow="(row) => $emit('editrow', row)"
      >
        <!-- Currency follows the party and dates; scanning adds item rows. -->
        <template
          v-if="$slots['exchange-rate'] && index === 0 && isFirstTab"
          #end
        >
          <slot name="exchange-rate" />
        </template>
        <template v-if="$slots.barcode && hasItemsTable(fields)" #table>
          <slot name="barcode" />
        </template>
      </MobileFormSection>
    </template>
    <LinkedRecordsSection
      v-if="linkedRecords && isFirstTab"
      :doc="doc"
      :config="linkedRecords"
    />

    <div class="h-10 flex-none" />
    <MobileFooter v-if="canPrint || showsSave || doc.canSubmit || footerStep">
      <FrappeButton
        v-if="canPrint"
        class="flex-1"
        size="lg"
        icon-left="lucide-printer"
        :label="t`Print`"
        @click="$emit('print')"
      />
      <FrappeButton
        v-if="showsSave"
        class="flex-1"
        size="lg"
        variant="solid"
        :label="t`Save`"
        :disabled="doc.isSyncing || !doc.canSave"
        @click="$emit('sync')"
      />
      <FrappeButton
        v-else-if="doc.canSubmit"
        class="flex-1"
        size="lg"
        variant="solid"
        :label="t`Submit`"
        @click="$emit('submit')"
      />
      <FrappeButton
        v-else-if="footerStep"
        class="flex-1"
        size="lg"
        variant="solid"
        :label="footerStep.nextStep!(doc)"
        @click="run(footerStep)"
      />
    </MobileFooter>
  </div>
</template>
<script setup lang="ts">
import {
  Alert as FrappeAlert,
  Button as FrappeButton,
  Dropdown as FrappeDropdown,
  TabButtons as FrappeTabButtons,
  type DropdownOptions,
} from 'frappe-ui';
import { t } from 'fyo';
import { fyo } from 'src/initFyo';
import { DocValue } from 'fyo/core/types';
import type { FrappeDoc } from 'src/frappe/document';
import { Action } from 'fyo/model/types';
import { Field } from 'schemas/types';
import PageHeader from 'src/components/PageHeader.vue';
import StatusPill from 'src/components/StatusPill.vue';
import MobileFooter from 'src/mobile/MobileFooter.vue';
import { revealActiveTab } from 'src/mobile/revealActiveTab';
import { ActionGroup, UIGroupedFields } from 'src/utils/types';
import {
  getGroupedActionsForDoc,
  toDropdownOptions,
} from 'src/utils/docActions';
import { getTabOptions } from 'src/utils/ui';
import { computed, nextTick, useTemplateRef, watch } from 'vue';
import { useRouter } from 'vue-router';
import MobileFormSection from './MobileFormSection.vue';
import LinkedRecordsSection from './LinkedRecordsSection.vue';

const props = defineProps<{
  doc: FrappeDoc;
  title: string;
  groupedFields: UIGroupedFields | null;
  activeTab: string;
  errors: Record<string, string>;
  missingFields: Field[];
  canPrint: boolean;
  canShowLinks: boolean;
}>();

const emit = defineEmits<{
  'update:activeTab': [tab: string];
  'value-change': [field: Field, value: DocValue];
  'row-change': [field: Field, value: DocValue, parentfield: Field];
  editrow: [row: FrappeDoc];
  sync: [];
  submit: [];
  print: [];
  'show-links': [];
}>();

const router = useRouter();

const tabOptions = computed(() => getTabOptions(props.groupedFields));

const activeSections = computed(() => {
  const tab = props.groupedFields?.get(props.activeTab);
  return [...(tab ?? props.groupedFields?.values().next().value ?? new Map())];
});

// Records the model lists on its saved documents, e.g. an item's prices.
const linkedRecords = computed(() =>
  (props.doc.constructor as typeof FrappeDoc).getLinkedRecords(fyo)
);

const isFirstTab = computed(
  () => props.activeTab === (tabOptions.value[0]?.value ?? props.activeTab)
);

const tabBar = useTemplateRef<HTMLElement>('tabBar');
watch(
  () => props.activeTab,
  async () => {
    await nextTick();
    revealActiveTab(tabBar.value);
  }
);

const unresolvedFields = computed(() =>
  props.missingFields.filter((field) => props.errors[field.fieldname])
);
const missingLabels = computed(() =>
  unresolvedFields.value.map((field) => field.label).join(', ')
);

const errorTabs = computed(() => {
  const tabs = new Set<string>();
  for (const [tab, sections] of props.groupedFields ?? []) {
    const fields = [...sections.values()].flat();
    if (fields.some((field) => props.errors[field.fieldname])) {
      tabs.add(tab);
    }
  }

  return tabs;
});

const actionGroups = computed(() => getGroupedActionsForDoc(props.doc));

const showsSave = computed(() => props.doc.canSave);

/** The next step runs from the footer unless saving or submitting comes first. */
const footerStep = computed(() =>
  showsSave.value || props.doc.canSubmit
    ? undefined
    : actionGroups.value
        .flatMap(({ actions }) => actions)
        .find((action) => action.nextStep)
);

/** Linked entries, then the document's action groups without the footer's step. */
const menuOptions = computed<DropdownOptions>(() => {
  const links: ActionGroup = {
    group: '',
    label: '',
    type: 'secondary',
    actions: props.canShowLinks
      ? [{ label: t`Linked entries`, action: () => emit('show-links') }]
      : [],
  };
  const groups = actionGroups.value.map((group) => ({
    ...group,
    actions: group.actions.filter((action) => action !== footerStep.value),
  }));
  return toDropdownOptions([links, ...groups], run);
});

/** The section of the table whose edited rows the last preview failed on. */
const failedSection = computed(() => {
  if (!props.doc.previewError) {
    return undefined;
  }

  const failed = activeSections.value.find(([, fields]) =>
    fields.some(
      (field: Field) =>
        field.fieldtype === 'Table' &&
        ((props.doc[field.fieldname] ?? []) as FrappeDoc[]).some(
          (row: FrappeDoc) => props.doc.isRowFailed(row)
        )
    )
  );
  return failed?.[0];
});

function hasItemsTable(fields: Field[]) {
  return fields.some((field) => field.fieldname === 'items');
}

function getTabOf(field: Field) {
  for (const [tab, sections] of props.groupedFields ?? []) {
    if ([...sections.values()].flat().includes(field)) {
      return tab;
    }
  }
}

async function showFirstError() {
  const [field] = unresolvedFields.value;
  const tab = field && getTabOf(field);
  if (!tab) {
    return;
  }

  emit('update:activeTab', tab);
  await nextTick();
  document
    .querySelector(`[data-fieldname="${field.fieldname}"]`)
    ?.scrollIntoView({ block: 'center', behavior: 'smooth' });
}

async function run(action: Action) {
  await action.action(props.doc, router);
}

defineExpose({ showFirstError });
</script>
