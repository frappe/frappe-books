import { Action } from 'fyo/model/types';
import { toServerFilters } from 'reports/serverReport';
import { ExportExtension } from 'reports/types';
import { handleErrorWithDialog } from 'src/errorHandling';
import { call } from 'src/web/api';
import {
  getExportActions,
  getServerExport,
  saveExportData,
} from '../commonExporter';
import { BaseGSTR } from './BaseGSTR';

export default function getGSTRExportActions(report: BaseGSTR): Action[] {
  return getExportActions(report, exportReport);
}

/** The server makes both files; it checks the right to export and the GSTIN. */
async function exportReport(extension: ExportExtension, report: BaseGSTR) {
  try {
    const data =
      extension === 'csv'
        ? await getServerExport(extension, report)
        : await getGstrJsonData(report);
    saveExportData(data, `${report.reportName}.${extension}`);
  } catch (error) {
    await handleErrorWithDialog(error, undefined, true);
  }
}

/** The GST portal JSON, built on the server from the rows the report shows. */
export async function getGstrJsonData(report: BaseGSTR): Promise<string> {
  const data = await call('frappe_books.reports.gstr_json.get_gstr_json', {
    report_name: report.serverReportName,
    filters: toServerFilters(report.filterMap),
  });
  return JSON.stringify(data);
}
