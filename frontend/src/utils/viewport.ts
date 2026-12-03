import { useMediaQuery } from '@vueuse/core';
import { computed, ref } from 'vue';

const isNarrow = useMediaQuery('(max-width: 767px)');

/** Set by the router while a desktop-only page is open in the desktop layout. */
export const isDesktopPageOpen = ref(false);

/**
 * Below the `md` breakpoint Books renders its phone layout. An open
 * desktop-only page keeps the desktop layout, so its work is not lost.
 */
export const isMobile = computed(
  () => isNarrow.value && !isDesktopPageOpen.value
);
