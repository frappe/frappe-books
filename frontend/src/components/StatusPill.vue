<template>
  <FrappeBadge :theme="badge.theme">{{ badge.label }}</FrappeBadge>
</template>
<script lang="ts">
import { Badge as FrappeBadge } from 'frappe-ui';
import type { FrappeDoc } from 'src/frappe/document';
import { BadgeData } from 'fyo/model/types';
import { LoyaltyProgram } from 'models/baseModels/LoyaltyProgram/LoyaltyProgram';
import { Party } from 'models/baseModels/Party/Party';
import {
  getDocStatus,
  getDocStatusBadge,
  getLoyaltyProgramBadge,
} from 'models/helpers';
import { Money } from 'pesa';
import { defineComponent, PropType } from 'vue';

export default defineComponent({
  components: { FrappeBadge },
  props: { doc: { type: Object as PropType<FrappeDoc>, required: true } },
  computed: {
    badge(): BadgeData {
      const status = getDocStatus(this.doc);
      if (status === 'Saved' && this.doc instanceof LoyaltyProgram) {
        return getLoyaltyProgramBadge(this.doc);
      }

      // Frappe serves parties, so this is the Frappe fieldname.
      const outstanding = this.doc.outstanding_amount as Money | undefined;
      if (
        status === 'Saved' &&
        this.doc instanceof Party &&
        outstanding &&
        !outstanding.isZero()
      ) {
        return {
          theme: 'amber',
          label: this.t`Unpaid ${this.formatAmount(outstanding)}`,
        };
      }

      const badge = getDocStatusBadge(this.doc);
      return { ...badge, label: this.getAmountLabel(status) ?? badge.label };
    },
  },
  methods: {
    getAmountLabel(status: string): string | undefined {
      // All in the company currency, as the server keeps them.
      const outstanding = this.doc.outstanding_amount as Money | undefined;
      const baseGrandTotal = this.doc.base_grand_total as Money | undefined;
      if (status === 'Unpaid' && outstanding) {
        return this.t`Unpaid ${this.formatAmount(outstanding)}`;
      }

      if (status === 'Partly Paid' && outstanding && baseGrandTotal) {
        // Redeemed loyalty points are not a payment.
        const loyalty = (this.doc.loyalty_amount as Money | undefined) ?? 0;
        const paid = baseGrandTotal.sub(loyalty).sub(outstanding);
        return this.t`Partly Paid ${this.formatAmount(paid)}`;
      }

      return undefined;
    },
    formatAmount(amount: Money): string {
      return this.fyo.format(amount, 'Currency');
    },
  },
});
</script>
