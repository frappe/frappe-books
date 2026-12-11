<template>
  <template v-if="itemGroups.length">
    <FrappeButton
      v-bind="$attrs"
      icon="lucide-list-filter"
      :label="t`Item Group`"
      :variant="itemGroup ? 'solid' : 'subtle'"
      @click="isOpen = true"
    />
    <FrappeBottomSheet v-model:open="isOpen" :title="t`Item Group`">
      <div
        role="listbox"
        :aria-label="t`Item Group`"
        class="flex flex-col px-2 pb-[max(env(safe-area-inset-bottom),1rem)]"
      >
        <FrappeItemListRow
          v-for="group in ['', ...itemGroups]"
          :key="group"
          as="button"
          type="button"
          size="lg"
          role="option"
          class="text-start"
          :selected="group === itemGroup"
          :aria-selected="group === itemGroup"
          @click="pick(group)"
        >
          <span class="block truncate">{{ group || t`All Items` }}</span>
          <template #suffix>
            <span
              v-if="group === itemGroup"
              class="lucide-check size-4 text-ink-gray-7"
              aria-hidden="true"
            />
          </template>
        </FrappeItemListRow>
      </div>
    </FrappeBottomSheet>
  </template>
</template>

<script setup lang="ts">
import { t } from 'fyo';
import {
  BottomSheet as FrappeBottomSheet,
  Button as FrappeButton,
  ItemListRow as FrappeItemListRow,
} from 'frappe-ui';
import { getPOSItemGroups } from 'src/utils/pos';
import { onMounted, ref } from 'vue';

/** Picks the item group the phone POS lists, from a sheet that fits any number of groups. */
defineOptions({ inheritAttrs: false });
defineProps<{ itemGroup: string }>();
const emit = defineEmits<{ setItemGroup: [group: string] }>();

const itemGroups = ref<string[]>([]);
const isOpen = ref(false);

onMounted(async () => {
  itemGroups.value = await getPOSItemGroups();
});

function pick(group: string) {
  isOpen.value = false;
  emit('setItemGroup', group);
}
</script>
