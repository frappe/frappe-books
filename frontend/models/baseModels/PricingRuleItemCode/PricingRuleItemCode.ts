import { FrappeDoc } from 'src/frappe/document';

/** A Books Pricing Rule Item Code row; its item is picked, not created, and the server gives it the item's UOM. */
export class PricingRuleItemCode extends FrappeDoc {
  static override presentation = {
    label: 'Pricing Rule Item Code',
    fields: { item_code: { create: false } },
  };
}
