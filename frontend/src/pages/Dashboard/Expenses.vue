<template>
  <div v-bind="phoneChartListeners" :class="cardClass">
    <FrappeDonutChart
      :title="t`Top expenses`"
      :subtitle="totalSpending"
      :loading="!isLoaded"
      :error="error"
      :dir="isMobile ? 'ltr' : undefined"
      :data="expenses"
      category="account"
      value="total"
      :center-label="t`Total spending`"
      :format="(value: number) => fyo.format(value, 'Currency')"
    >
      <!-- A full total overflows the hole (frappe/frappe-ui#1259); the subtitle keeps it in full. -->
      <template #center="{ label, value, percent }">
        <div
          class="truncate text-center text-xl font-semibold tabular-nums text-ink-gray-8"
        >
          {{ compactCurrency(value) }}
        </div>
        <div
          class="flex items-baseline justify-center gap-1 text-xs text-ink-gray-5"
        >
          <span class="min-w-0 truncate">{{ label }}</span>
          <span v-if="percent !== undefined" class="shrink-0">
            {{ percent < 1 ? '<1%' : `${Math.round(percent)}%` }}
          </span>
        </div>
      </template>
      <template #empty>
        <span class="text-p-sm text-ink-gray-5">
          {{ t`No expenses in this period` }}
        </span>
      </template>
      <template #error>
        <ChartLoadError @retry="loadData" />
      </template>
    </FrappeDonutChart>
  </div>
</template>

<script lang="ts">
import { DonutChart as FrappeDonutChart } from 'frappe-ui/charts';
import { getDashboardData } from 'src/utils/dashboard';
import { defineComponent } from 'vue';
import DashboardChartBase from './BaseDashboardChart.vue';
import ChartLoadError from './ChartLoadError.vue';

type Expense = { account: string; total: number };

export default defineComponent({
  name: 'Expenses',
  components: {
    ChartLoadError,
    FrappeDonutChart,
  },
  extends: DashboardChartBase,
  data: () => ({
    expenses: [] as Expense[],
  }),
  computed: {
    totalSpending(): string | undefined {
      if (!this.expenses.length) {
        return;
      }

      const total = this.expenses.reduce((sum, row) => sum + row.total, 0);
      return this.t`Total spending: ${this.fyo.format(total, 'Currency')}`;
    },
  },
  methods: {
    fetchData() {
      return getDashboardData<Expense[]>('get_top_expenses', this.period);
    },
    setData(expenses: Expense[]) {
      this.expenses = expenses;
    },
  },
});
</script>
