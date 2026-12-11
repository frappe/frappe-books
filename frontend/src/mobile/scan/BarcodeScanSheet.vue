<template>
  <FrappeBottomSheet v-model:open="isOpen" :title="t`Scan barcode`">
    <div
      class="flex flex-col gap-3 px-4 pb-[max(env(safe-area-inset-bottom),1rem)]"
    >
      <div
        :id="viewfinderId"
        ref="viewfinder"
        class="min-h-48 w-full overflow-hidden rounded-6 bg-black"
      />
      <p
        class="text-center text-p-base"
        :class="error ? 'text-ink-red-7' : 'text-ink-gray-6'"
        :role="error ? 'alert' : undefined"
      >
        {{ error || t`Point the camera at a barcode.` }}
      </p>
      <slot />
      <FrappeButton
        size="lg"
        :variant="continuous ? 'solid' : 'subtle'"
        :label="continuous ? t`Done` : t`Cancel`"
        @click="isOpen = false"
      />
    </div>
  </FrappeBottomSheet>
</template>
<script setup lang="ts">
import { t } from 'fyo';
import {
  BottomSheet as FrappeBottomSheet,
  Button as FrappeButton,
} from 'frappe-ui';
import { onBeforeUnmount, ref, useId, useTemplateRef, watch } from 'vue';
import { startScanner, type Html5Qrcode } from './html5Qrcode';

/** The camera's barcode reader. `continuous` keeps it reading until Done. */
const props = defineProps<{ continuous?: boolean }>();
const isOpen = defineModel<boolean>('open', { required: true });
const emit = defineEmits<{ scan: [code: string] }>();

// The camera reads a code held in view on every frame.
const REPEAT_INTERVAL = 1500;

const viewfinderId = `barcode-viewfinder-${useId()}`;
const viewfinder = useTemplateRef<HTMLElement>('viewfinder');
const error = ref('');
let scanner: Html5Qrcode | null = null;
let lastScan = { code: '', time: 0 };

// The camera runs while the sheet's viewfinder is on screen.
watch(viewfinder, (element) => void (element ? start() : stop()));
onBeforeUnmount(stop);

async function start() {
  error.value = '';
  lastScan = { code: '', time: 0 };
  try {
    scanner = await startScanner(viewfinderId, onScan);
    // The sheet can close while the camera starts.
    if (!viewfinder.value) {
      await stop();
    }
  } catch (reason) {
    error.value = String(reason).includes('NotAllowedError')
      ? t`Camera access is blocked. Allow it in the browser settings, or type the barcode.`
      : t`Could not start the camera: ${String(reason)}`;
  }
}

async function onScan(code: string) {
  // Frames keep decoding until the camera stops.
  if (!scanner || isRepeat(code)) {
    return;
  }

  navigator.vibrate?.(40);
  if (props.continuous) {
    emit('scan', code);
    return;
  }

  await stop();
  isOpen.value = false;
  emit('scan', code);
}

function isRepeat(code: string): boolean {
  const now = Date.now();
  const repeat =
    code === lastScan.code && now - lastScan.time < REPEAT_INTERVAL;
  lastScan = { code, time: now };
  return repeat;
}

async function stop() {
  const current = scanner;
  scanner = null;
  if (current?.isScanning) {
    await current.stop();
  }
  current?.clear();
}
</script>
