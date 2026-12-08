<template>
  <div class="grid grid-cols-[1fr_2fr] gap-2">
    <FrappeButton
      v-if="!isSubmitted"
      size="lg"
      :label="t`Hold`"
      @click="$emit('save')"
    />
    <FrappeButton
      size="lg"
      variant="solid"
      :class="{ 'col-span-full': isSubmitted }"
      :disabled="disablePay"
      :label="payLabel"
      @click="$emit('pay')"
    />
  </div>
</template>

<script setup lang="ts">
import { Button as FrappeButton } from 'frappe-ui';
import { t } from 'fyo';
import { Money } from 'pesa';
import { fyo } from 'src/initFyo';
import { computed } from 'vue';

const props = defineProps<{
  disablePay?: boolean;
  isReturn?: boolean;
  isSubmitted?: boolean;
  grandTotal?: Money;
}>();
defineEmits<{ save: []; pay: [] }>();

const payLabel = computed(() => {
  const amount = fyo.format(props.grandTotal ?? fyo.pesa(0), 'Currency');
  return props.isReturn ? t`Refund ${amount}` : t`Pay ${amount}`;
});
</script>
