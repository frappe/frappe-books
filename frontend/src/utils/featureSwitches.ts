import type { Feature } from 'fyo/utils/features';
import { ModelNameEnum } from 'models/types';
import { getReports, type ReportName } from 'reports';
import { fyo } from 'src/initFyo';

/**
 * The schemas each feature switch shows. While a switch is off, its schemas'
 * lists, new entries and imports are not offered; a schema under two
 * switches needs both.
 */
const FEATURE_SCHEMAS: [Feature, string[]][] = [
  [
    'enable_inventory',
    [
      ModelNameEnum.StockEntry,
      ModelNameEnum.DeliveryNote,
      ModelNameEnum.PurchaseReceipt,
      ModelNameEnum.Warehouse,
      ModelNameEnum.StockLedgerEntry,
      ModelNameEnum.Batch,
      ModelNameEnum.SerialNo,
    ],
  ],
  ['enable_batches', [ModelNameEnum.Batch]],
  ['enable_serial_number', [ModelNameEnum.SerialNo]],
  ['enable_price_list', [ModelNameEnum.PriceList, ModelNameEnum.ItemPrice]],
  ['enable_pricing_rule', [ModelNameEnum.PricingRule]],
  ['enable_coupon_code', [ModelNameEnum.CouponCode]],
  ['enable_lead', [ModelNameEnum.Lead]],
  [
    'enable_loyalty_point_program',
    [ModelNameEnum.LoyaltyProgram, ModelNameEnum.LoyaltyPointEntry],
  ],
  ['enable_item_group', [ModelNameEnum.ItemGroup]],
  ['enable_item_enquiry', [ModelNameEnum.ItemEnquiry]],
  ['enable_form_customization', [ModelNameEnum.CustomForm]],
  [
    'enable_point_of_sale',
    [
      ModelNameEnum.POSProfile,
      ModelNameEnum.POSOpeningEntry,
      ModelNameEnum.POSClosingEntry,
      ModelNameEnum.ItemEnquiry,
    ],
  ],
];

/**
 * Whether the features a route or a schema needs are on. Who may open it is
 * `canOpen`'s to say.
 */
export function isSwitchedOn(routeOrSchema: string): boolean {
  if (!routeOrSchema.startsWith('/')) {
    return isSchemaOn(routeOrSchema);
  }

  const [, page, name] = routeOrSchema.split('/');
  if (page === 'list') {
    return isSchemaOn(name);
  }

  if (page === 'report') {
    return isReportOn(name as ReportName);
  }

  return page !== 'pos' || fyo.isFeatureOn('enable_point_of_sale');
}

function isSchemaOn(schemaName: string): boolean {
  return FEATURE_SCHEMAS.every(
    ([feature, schemaNames]) =>
      !schemaNames.includes(schemaName) || fyo.isFeatureOn(feature)
  );
}

/** Stock reports need inventory, and GST returns a GSTIN. */
function isReportOn(name: ReportName): boolean {
  const report = getReports()[name];
  if (report?.isInventory) {
    return fyo.isFeatureOn('enable_inventory');
  }

  return !report?.title.startsWith('GST') || hasGstin();
}

function hasGstin(): boolean {
  return !!fyo.singles?.AccountingSettings?.gstin;
}
