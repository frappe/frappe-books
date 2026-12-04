import type { DocValueMap } from 'fyo/core/types';
import { FiltersMap, ListViewSettings } from 'fyo/model/types';
import { FrappeDoc } from 'src/frappe/document';

/**
 * Books Coupon Code, served by Frappe. A coupon is named by its code, which
 * the server's preview makes from its name until the user types one.
 */
export class CouponCode extends FrappeDoc {
  static override doctype = 'Books Coupon Code';
  static override presentation = {
    label: 'Coupon Code',
    nameField: { label: 'Coupon Code' },
    quickEditFields: [
      'name',
      'pricing_rule',
      'valid_from',
      'valid_to',
      'maximum_use',
      'used',
    ],
    fields: { pricing_rule: { create: false } },
  };
  static override previewMethod = 'preview';

  /** A new coupon takes the code the server gives it. */
  override applyPreview(previewed: DocValueMap) {
    super.applyPreview(previewed);
    if (this.notInserted && previewed.name) {
      this.name = previewed.name as string;
    }
  }

  // Pricing rules are Frappe-backed, so their filters use Frappe fieldnames.
  static filters: FiltersMap = {
    pricing_rule: () => [['is_coupon_code_based', '=', 1]],
  };

  static getListViewSettings(): ListViewSettings {
    return {
      columns: ['name', 'coupon_name', 'pricing_rule', 'maximum_use', 'used'],
    };
  }
}
