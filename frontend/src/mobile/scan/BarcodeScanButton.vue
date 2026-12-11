<template>
  <FrappeButton
    v-bind="$attrs"
    icon="lucide-scan-barcode"
    :label="t`Scan barcode`"
    @click="isOpen = true"
  />
  <BarcodeScanSheet
    v-model:open="isOpen"
    :continuous="continuous"
    @scan="(code: string) => emit('scan', code)"
  >
    <slot />
  </BarcodeScanSheet>
</template>
<script setup lang="ts">
import { Button as FrappeButton } from 'frappe-ui';
import { ref } from 'vue';
import BarcodeScanSheet from './BarcodeScanSheet.vue';

/** Opens the phone camera and reports the first barcode it reads, or each one if `continuous`. */
defineOptions({ inheritAttrs: false });
defineProps<{ continuous?: boolean }>();
const emit = defineEmits<{ scan: [code: string] }>();
const isOpen = ref(false);
</script>
