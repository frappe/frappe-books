<script lang="ts">
import { DEFAULT_CURRENCY, DEFAULT_LOCALE } from 'fyo/utils/consts';
import { latinDigitsLocale } from 'fyo/utils/format';
import { fyo } from 'src/initFyo';
import { getAxisLabels, getCompactCurrencyFormat } from 'src/utils/chart';
import { PeriodKey } from 'src/utils/types';
import { isMobile } from 'src/utils/viewport';
import { PropType } from 'vue';
import { defineComponent } from 'vue';

export default defineComponent({
  props: {
    period: { type: String as PropType<PeriodKey>, default: 'This Year' },
  },
  data() {
    return {
      isLoaded: false,
      error: null as string | null,
      /** Counts loads, so only the latest one shows. */
      latestLoad: 0,
    };
  },
  computed: {
    isMobile(): boolean {
      return isMobile.value;
    },
    /** Phones set each widget on its own card. */
    cardClass(): string | undefined {
      return this.isMobile
        ? 'overflow-hidden rounded-6 border bg-surface-base p-3'
        : undefined;
    },
    /**
     * frappe-ui charts mishandle taps: the tooltip closes when the finger
     * lifts, and the focus that follows moves it to the first month. Keeping
     * touch events from the chart lets the tap's mouse events show it instead
     * (frappe/frappe-ui#1222).
     */
    phoneChartListeners() {
      if (!this.isMobile) {
        return {};
      }

      const stop = (event: Event) => event.stopPropagation();
      return {
        onTouchstartCapture: stop,
        onTouchmoveCapture: stop,
        onTouchendCapture: stop,
        onMousedown: (event: Event) => event.preventDefault(),
      };
    },
    locale(): string {
      return latinDigitsLocale(
        (fyo.singles.SystemSettings?.locale as string | undefined) ??
          DEFAULT_LOCALE
      );
    },
    axisLabels() {
      return getAxisLabels(this.locale, this.isMobile);
    },
    /**
     * frappe-ui's grid fits the x labels to an 11px line, which cuts off
     * their descenders; leave room under them until frappe-ui does.
     */
    axisChartOptions() {
      return { grid: { bottom: 4 } };
    },
    /** Amounts short enough for a small space, e.g. "₹ 1.2L". */
    compactCurrency(): (value: number) => string {
      const currency =
        (fyo.singles.SystemSettings?.currency as string | undefined) ??
        DEFAULT_CURRENCY;
      return getCompactCurrencyFormat(
        this.locale,
        fyo.currencySymbols[currency]
      );
    },
  },
  watch: {
    period: 'loadData',
  },
  async activated() {
    await this.loadData();
  },
  methods: {
    /** A value axis or tooltip amount; frappe-ui formats a blank cell as NaN before it drops it. */
    formatAmount(value: number): string {
      return fyo.format(value || 0, 'Currency');
    },
    async loadData() {
      const load = ++this.latestLoad;
      this.error = null;
      try {
        const data = await this.fetchData();
        // A newer load, for the period now chosen, shows its data.
        if (load !== this.latestLoad) {
          return;
        }

        this.setData(data);
        this.isLoaded = true;
      } catch (error) {
        if (load !== this.latestLoad) {
          return;
        }

        this.error = String(error);
        console.error(error);
      }
    },
    fetchData(): Promise<unknown> {
      return Promise.resolve(null);
    },
    setData(_data: unknown) {},
  },
});
</script>
