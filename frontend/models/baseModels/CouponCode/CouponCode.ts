import { FiltersMap, ListViewSettings } from 'fyo/model/types';
import { FrappeDoc } from 'src/frappe/document';

/**
 * Books Coupon Code, served by Frappe. A coupon is named by its name; cashiers
 * type its code, which the server makes from the name until the user types one.
 */
export class CouponCode extends FrappeDoc {
  static override doctype = 'Books Coupon Code';
  static override presentation = {
    label: 'Coupon Code',
    quickEditFields: [
      'coupon_name',
      'coupon_code',
      'pricing_rule',
      'valid_from',
      'valid_upto',
      'maximum_use',
      'used',
    ],
    fields: {
      pricing_rule: { create: false },
      // Books' coupons are promotional; ERPNext's type has no default.
      coupon_type: { default: 'Promotional' },
    },
  };
  static override previewMethod = 'preview';

  // Pricing rules are Frappe-backed, so their filters use Frappe fieldnames.
  static filters: FiltersMap = {
    pricing_rule: () => [['coupon_code_based', '=', 1]],
  };

  static getListViewSettings(): ListViewSettings {
    return {
      columns: ['name', 'coupon_code', 'pricing_rule', 'maximum_use', 'used'],
    };
  }
}

