<template>
  <div class="flex flex-1 flex-col">
    <PageHeader :title="t`Not found`" />
    <EmptyState
      class="flex-1"
      icon="lucide-file-question"
      :title="t`Page not found`"
      :description="t`The link may be wrong, or the entry is gone.`"
    >
      <FrappeButton
        class="mt-2"
        :label="t`Go to Dashboard`"
        @click="$router.push('/')"
      />
    </EmptyState>
  </div>
</template>
<script setup lang="ts">
import { Button as FrappeButton } from 'frappe-ui';
import EmptyState from 'src/components/EmptyState.vue';
import PageHeader from 'src/components/PageHeader.vue';
</script>
