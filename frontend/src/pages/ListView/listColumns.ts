import type {
  ColumnConfig,
  ListViewSettings,
  RenderData,
} from 'fyo/model/types';
import type { Field } from 'schemas/types';
import { getDocType } from 'src/frappe/doctypes';
import { getFields, getSchema } from 'src/frappe/registry';
import { isNumeric } from 'src/utils';
import { fyo } from 'src/initFyo';

export type ListColumn = ColumnConfig | Field;

/** What an empty list shows: the model's words, else `fallback`. */
export function getEmptyState(
  listConfig: ListViewSettings | undefined,
  isFiltered: boolean,
  fallback: { title: string; description?: string; createLabel: string }
): { title: string; description?: string; createLabel: string } {
  const own = listConfig?.emptyState;
  if (!own) {
    return fallback;
  }

  // A model's filtered title says it all, as the design's lists do.
  if (isFiltered) {
    return own.filteredTitle
      ? { ...fallback, title: own.filteredTitle, description: undefined }
      : fallback;
  }

  return {
    title: own.title,
    description: own.description,
    createLabel: own.createLabel ?? fallback.createLabel,
  };
}

/**
 * The list view's columns, or the name and quick edit fields without them.
 * Columns the DocType lacks, or the user cannot read, are left out.
 */
export function getListColumns(
  schemaName: string,
  listConfig?: ListViewSettings
): ListColumn[] {
  let columns = listConfig?.columns ?? [];
  if (columns.length === 0) {
    columns = getSchema(schemaName)?.quickEditFields ?? [];
    columns = [...new Set(['name', ...columns])];
  }

  // A DocType whose links show titles lists them too.
  const { meta } = getDocType(schemaName);
  const title = meta.show_title_field_in_link ? meta.title_field : undefined;
  const shown = columns.flatMap((column): ListColumn[] => {
    if (typeof column === 'object') {
      return [column];
    }

    const fieldname = column === 'name' && title ? title : column;
    return getFields(schemaName, [fieldname]).filter((f) => !f.unreadable);
  });
  return shown;
}

/**
 * Fixed tracks for dates, numbers and badges; text shares what is left but
 * keeps room to name the row, and a narrower list scrolls sideways.
 */
export function getColumnTrack(column: ListColumn): string {
  if ((column as ColumnConfig).badge) {
    return '7rem';
  }
  if (column.fieldtype === 'Date') {
    return '8rem';
  }
  // Room for a label like Outstanding Amount and its sort arrow.
  if (isNumeric(column.fieldtype)) {
    return '10rem';
  }
  return 'minmax(8rem, 1fr)';
}

export function isField(column: ListColumn): column is Field {
  return !(column as ColumnConfig).display && !(column as ColumnConfig).badge;
}

export function formatColumnValue(row: RenderData, column: ListColumn): string {
  const value = row[column.fieldname];
  if (isField(column)) {
    return fyo.format(value, column);
  }

  return column.display?.(value, fyo) ?? '';
}
