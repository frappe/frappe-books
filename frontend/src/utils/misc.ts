import { DocValue, DocValueMap } from 'fyo/core/types';
import { ModelNameEnum } from 'models/types';
import { getReports, type ReportName } from 'reports/index';
import type { Report } from 'reports/Report';
import { getDefaultFilters } from 'src/components/Report/Mobile/MobileFilters';
import type { Filter } from 'src/frappe/api';
import { newFrappeDoc } from 'src/frappe/documents';
import { getField } from 'src/frappe/registry';
import { toDocValue } from 'src/frappe/values';
import { fyo } from 'src/initFyo';
import type { RawValue } from 'schemas/types';
import { reactive } from 'vue';

/** A new wizard, in the browser's time zone until Frappe's setup sets the system one. */
export function getSetupWizardDoc() {
  const timeZone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  return newFrappeDoc(ModelNameEnum.SetupWizard, { time_zone: timeZone });
}

export const docsPathMap: Record<string, string | undefined> = {
  // Analytics
  Dashboard: 'books/dashboard',
  Reports: 'books/reports',
  GeneralLedger: 'books/general-ledger',
  ProfitAndLoss: 'books/profit-and-loss-statement',
  BalanceSheet: 'books/balance-sheet',
  TrialBalance: 'books/trial-balance',
  GSTR1: 'books/gst-reports',
  GSTR2: 'books/gst-reports',

  // Transactions
  [ModelNameEnum.Quotation]: 'books/sales-quotes',
  [ModelNameEnum.SalesInvoice]: 'books/sales-invoices',
  [ModelNameEnum.PurchaseInvoice]: 'books/purchase-invoices',
  [ModelNameEnum.PaymentEntry]: 'books/payments',
  [ModelNameEnum.JournalEntry]: 'books/journal-entries',
  [ModelNameEnum.LoyaltyProgram]: 'books/loyalty-program',
  [ModelNameEnum.PricingRule]: 'books/pricing-rule',
  [ModelNameEnum.CouponCode]: 'books/coupon-code',

  // Inventory
  [ModelNameEnum.StockEntry]: 'books/stock-movement',
  [ModelNameEnum.DeliveryNote]: 'books/shipment',
  [ModelNameEnum.PurchaseReceipt]: 'books/purchase-receipt',
  StockLedger: 'books/stock-ledger',
  StockBalance: 'books/stock-balance',
  [ModelNameEnum.Batch]: 'books/batches',
  [ModelNameEnum.SerialNo]: 'books/serial-number',

  // Entries
  Entries: 'books',
  [ModelNameEnum.Customer]: 'books/party',
  [ModelNameEnum.Supplier]: 'books/party',
  [ModelNameEnum.Item]: 'books/items',
  [ModelNameEnum.ItemTaxTemplate]: 'books/taxes',
  [ModelNameEnum.SalesTaxesAndChargesTemplate]: 'books/taxes',
  [ModelNameEnum.PurchaseTaxesAndChargesTemplate]: 'books/taxes',
  [ModelNameEnum.PriceList]: 'books/price-list',
  [ModelNameEnum.ItemPrice]: 'books/price-list',
  [ModelNameEnum.PrintFormat]: 'books/print-templates',

  // Miscellaneous
  Search: 'books/quick-search',
  NumberSeries: 'books/number-series',
  ImportWizard: 'books/import-wizard',
  Settings: 'books/settings',
  ChartOfAccounts: 'books/chart-of-accounts',
  [ModelNameEnum.CustomForm]: 'books/customize-form',
};

/**
 * Values a new document takes from the filters of its list or link, as
 * Frappe's list does: each `=` filter, or an `in` filter's first value but
 * Both, on a field users enter.
 */
export function getNewDocValues(
  schemaName: string,
  filters: Filter[]
): DocValueMap {
  const values: DocValueMap = {};
  for (const filter of filters) {
    const field = getField(schemaName, filter[0]);
    const value = getFilterChoice(filter);
    if (field && !field.meta && !field.readOnly && value !== undefined) {
      values[field.fieldname] = toDocValue(value as RawValue, field, fyo);
    }
  }

  return values;
}

function getFilterChoice([, operator, value]: Filter): unknown {
  if (operator === '=') {
    return value;
  }

  if (operator === 'in' && Array.isArray(value)) {
    return value.find((option) => option !== 'Both');
  }
}

export function getIsMac() {
  return navigator.userAgent.indexOf('Mac') !== -1;
}

export async function getReport(
  name: ReportName,
  filters: Record<string, DocValue> = {}
) {
  const cachedReport = fyo.store.reports[name];
  if (cachedReport) {
    return cachedReport;
  }

  // Reactive, so refreshing the cached report updates the pages showing it.
  const ReportClass = getReports()[name];
  if (!ReportClass) {
    throw new Error(`No report ${name}`);
  }

  const report = reactive(new ReportClass(fyo)) as unknown as Report;
  await report.initialize(filters);
  fyo.store.reports[name] = report;
  return report;
}

/**
 * Load a report when it is first shown, and refetch its data when shown
 * again. Given filters replace the user's, and the rest take their defaults.
 * Either way the server runs it once.
 */
export async function showReport(
  name: ReportName,
  filters?: Record<string, DocValue>
): Promise<Report> {
  const report = fyo.store.reports[name];
  if (!report) {
    return getReport(name, filters);
  }

  if (filters) {
    const defaults = await getDefaultFilters(report);
    await report.setFilters({ ...defaults, ...filters });
  }

  await report.setReportData(undefined, true);
  return report;
}
