<template>
  <div class="flex items-center gap-2">
    <FrappeButton
      icon-left="lucide-pause"
      :label="t`Held`"
      @click="$emit('held')"
    />
    <FrappeButton
      v-if="enableReturns"
      icon-left="lucide-undo-2"
      :label="t`Return`"
      @click="$emit('return')"
    />
    <FrappeButton
      icon-left="lucide-receipt-text"
      :label="t`Sales invoices`"
      @click="$emit('invoices')"
    />
    <FrappeButton
      v-if="fyo.isFeatureOn('enable_item_enquiry')"
      icon-left="lucide-square-pen"
      :label="t`Item enquiry`"
      @click="$emit('enquiry')"
    />
    <FrappeDivider orientation="vertical" class="h-5" />
    <FrappeButton :label="t`Close shift`" @click="$emit('closeShift')" />
  </div>
</template>

<script setup lang="ts">
import { Button as FrappeButton, Divider as FrappeDivider } from 'frappe-ui';
import { t } from 'fyo';
import { fyo } from 'src/initFyo';

defineProps<{ enableReturns?: boolean }>();
defineEmits<{
  held: [];
  return: [];
  invoices: [];
  enquiry: [];
  closeShift: [];
}>();
</script>
