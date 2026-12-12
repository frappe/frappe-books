<template>
  <div v-bind="phoneChartListeners" :class="cardClass">
    <FrappeBarChart
      :title="t`Profit and Loss`"
      :loading="!isLoaded"
      :error="error"
      :dir="isMobile ? 'ltr' : undefined"
      :data="hasData ? chartData.rows : []"
      x="yearmonth"
      :y="['profit', 'loss']"
      stacked
      palette="diverging"
      :series-config="chartData.seriesConfig"
      :x-axis="chartData.xAxis"
      :y-axis="chartData.yAxis"
      :echart-options="axisChartOptions"
    >
      <template #empty>
        <span class="text-p-sm text-ink-gray-5">
          {{ t`No transactions in this period` }}
        </span>
      </template>
      <template #error>
        <ChartLoadError @retry="loadData" />
      </template>
    </FrappeBarChart>
  </div>
</template>
<script lang="ts">
import { BarChart as FrappeBarChart } from 'frappe-ui/charts';
import { fyo } from 'src/initFyo';
import { formatXLabels } from 'src/utils/chart';
import {
  getDashboardData,
  MonthlyBalance,
  MonthlyData,
} from 'src/utils/dashboard';
import DashboardChartBase from './BaseDashboardChart.vue';
import ChartLoadError from './ChartLoadError.vue';
import { defineComponent } from 'vue';

export default defineComponent({
  name: 'ProfitAndLoss',
  components: {
    ChartLoadError,
    FrappeBarChart,
  },
  extends: DashboardChartBase,
  data: () => ({
    data: [] as MonthlyBalance[],
    hasData: false,
  }),
  computed: {
    chartData() {
      const format = (value: number) => fyo.format(value ?? 0, 'Currency');
      return {
        // A month is a profit or a loss, so it fills one of the two series.
        rows: this.data.map(({ yearmonth, balance }) =>
          balance < 0
            ? { yearmonth, loss: balance }
            : { yearmonth, profit: balance }
        ),
        seriesConfig: {
          profit: { label: this.t`Profit` },
          loss: { label: this.t`Loss` },
        },
        xAxis: {
          type: 'category' as const,
          format: formatXLabels,
          echartOptions: this.axisLabels.x,
        },
        yAxis: { format, echartOptions: this.axisLabels.y },
      };
    },
  },
  methods: {
    fetchData() {
      return getDashboardData<MonthlyData<MonthlyBalance>>(
        'get_profit_and_loss',
        this.period
      );
    },
    setData({ months, has_data }: MonthlyData<MonthlyBalance>) {
      this.data = months;
      this.hasData = has_data;
    },
  },
});
</script>
