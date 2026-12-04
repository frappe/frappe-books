import { FrappeDoc } from 'src/frappe/document';

/** A Books Pricing Rule Item row; its item is picked, not created, and the server fills its unit from it. */
export class PricingRuleItem extends FrappeDoc {
  static override presentation = {
    label: 'Pricing Rule Item',
    fields: { item: { create: false } },
  };
}
