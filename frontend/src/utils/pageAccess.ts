import { getReports, type ReportName } from 'reports';
import { canOpenReport } from 'reports/serverReport';
import { getImportableSchemaNames } from 'src/importer';
import { fyo } from 'src/initFyo';

/** Pages that need a right, by their route's first part. */
const pageRights: Record<string, () => boolean> = {
  'chart-of-accounts': () => fyo.can('Account', 'read'),
  'import-wizard': () => getImportableSchemaNames(fyo).length > 0,
  settings: canEditSettings,
};

/** Whether the user can read the list, open the report or use the page the route shows. */
export function canOpen(route: string): boolean {
  const [, page, name] = route.split('/');
  if (page === 'list') {
    return fyo.can(name, 'read');
  }

  if (page === 'report') {
    const report = getReports()[name as ReportName];
    return !!report && canOpenReport(report.serverReportName);
  }

  return pageRights[page]?.() ?? true;
}

/** Whether the user may change the settings, which the Setup group gathers. */
export function canEditSettings(): boolean {
  return fyo.can('SystemSettings', 'write');
}
