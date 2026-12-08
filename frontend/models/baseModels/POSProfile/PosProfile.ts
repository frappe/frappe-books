import { FiltersMap } from 'fyo/model/types';
import { FrappeDoc } from 'src/frappe/document';
import { withoutCreate } from 'src/frappe/schema';

/** Books POS Profile, served by Frappe: what a POS counter sells and allows. */
export class POSProfile extends FrappeDoc {
  static override doctype = 'Books POS Profile';
  static override presentation = {
    label: 'POS Profile',
    nameField: { label: 'Profile' },
    quickEditFields: [
      'name',
      'customer',
      'warehouse',
      'print_format',
      'item_visibility',
      'allow_rate_change',
      'hide_unavailable_items',
      'allow_discount_change',
      'ignore_pricing_rule',
    ],
    fields: withoutCreate(['print_format']),
  };

  declare customer?: string;
  declare warehouse?: string;
  declare print_format?: string;
  declare item_visibility?: string;
  declare allow_rate_change?: boolean;
  declare hide_unavailable_items?: boolean;
  declare allow_discount_change?: boolean;
  declare ignore_pricing_rule?: boolean;

  static filters: FiltersMap = {
    print_format: () => [['doc_type', '=', 'Books Sales Invoice']],
  };
}
