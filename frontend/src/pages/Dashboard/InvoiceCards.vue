<template>
  <!-- A phone card is the link: its title and a link button do not fit side by side. -->
  <component
    :is="isMobile && hasList(card) ? 'RouterLink' : 'div'"
    v-for="card in cards"
    :key="card.title"
    :to="isMobile && hasList(card) ? getListRoute(card.paid) : undefined"
    :class="cardClass"
  >
    <!-- The card clips at its top edge and the link button overflows the
      title row; the negative margin makes room without moving the card
      (frappe/frappe-ui#1255). -->
    <FrappeNumberCard
      :title="card.title"
      :value="card.value"
      :format="valueFormat"
      :loading="!isLoaded"
      :error="error"
      :card="false"
      class="-mt-2 pt-2"
    >
      <template v-if="!isMobile && hasList(card)" #actions>
        <FrappeButton
          variant="ghost"
          :size="isMobile ? 'md' : 'sm'"
          icon="lucide-arrow-up-right"
          :label="card.linkLabel"
          :tooltip="card.linkLabel"
          :route="getListRoute(card.paid)"
        />
      </template>
      <template #error>
        <ChartLoadError @retry="loadData" />
      </template>
    </FrappeNumberCard>
  </component>
</template>
<script lang="ts">
import { t } from 'fyo';
import { Button as FrappeButton } from 'frappe-ui';
import { NumberCard as FrappeNumberCard } from 'frappe-ui/charts';
import { getDocType } from 'src/frappe/doctypes';
import { getSchema } from 'src/frappe/registry';
import { fyo } from 'src/initFyo';
import {
  getInvoiceListFilters,
  getInvoiceSummary,
  InvoiceSummary,
} from 'src/utils/dashboard';
import { defineComponent } from 'vue';
import BaseDashboardChart from './BaseDashboardChart.vue';
import ChartLoadError from './ChartLoadError.vue';

/** Paid and unpaid totals of an invoice doctype, each opening its list. */
export default defineComponent({
  name: 'InvoiceCards',
  components: {
    ChartLoadError,
    FrappeButton,
    FrappeNumberCard,
  },
  extends: BaseDashboardChart,
  props: {
    schemaName: { type: String, required: true },
    paidTitle: { type: String, required: true },
    unpaidTitle: { type: String, required: true },
  },
  data() {
    return { summary: null as InvoiceSummary | null };
  },
  computed: {
    cards() {
      const { summary, paidTitle, unpaidTitle } = this;
      return [
        {
          paid: true,
          title: paidTitle,
          value: summary?.paid ?? null,
          count: summary?.paid_count ?? 0,
          linkLabel: t`View paid invoices`,
        },
        {
          paid: false,
          title: unpaidTitle,
          value: summary?.unpaid ?? null,
          count: summary?.unpaid_count ?? 0,
          linkLabel: t`View unpaid invoices`,
        },
      ];
    },
    valueFormat(): (value: number) => string {
      return this.isMobile
        ? this.compactCurrency
        : (value) => fyo.format(value, 'Currency');
    },
  },
  methods: {
    hasList(card: { count: number }): boolean {
      return !!this.summary && card.count > 0;
    },
    getListRoute(paid: boolean) {
      const schemaLabel = getSchema(this.schemaName)!.label;
      const label = paid ? t`Paid ${schemaLabel}` : t`Unpaid ${schemaLabel}`;
      const filters = getInvoiceListFilters(this.summary!, paid);
      return {
        path: `/list/${this.schemaName}/${label}`,
        query: { filters: JSON.stringify(filters) },
      };
    },
    fetchData() {
      const { doctype } = getDocType(this.schemaName);
      return getInvoiceSummary(doctype, this.period);
    },
    setData(summary: InvoiceSummary) {
      this.summary = summary;
    },
  },
});
</script>
