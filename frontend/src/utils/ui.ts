/**
 * Utils to do UI stuff such as opening dialogs, toasts, etc.
 * Basically anything that may directly or indirectly import a Vue file.
 */
import { t } from 'fyo';
import type { DocValueMap } from 'fyo/core/types';
import type { FrappeDoc } from 'src/frappe/document';
import { ValueError } from 'fyo/utils/errors';
import { Schema } from 'schemas/types';
import { getCount, type Filter } from 'src/frappe/api';
import { getModel } from 'src/frappe/registry';
import { newFrappeDoc } from 'src/frappe/documents';
import { fyo } from 'src/initFyo';
import router from 'src/router';
import { assertIsType } from 'utils/index';
import { SelectFileOptions } from 'utils/types';
import { RouteLocationRaw } from 'vue-router';
import { selectFile } from './browser';
import { isFieldShown } from './doc';
import { showToast } from './interactive';
import { showSidebar } from './refs';
import { QuickEditOptions, SettingsTab, UIGroupedFields } from './types';

export const toastDurationMap = {
  short: 2_500,
  long: 5_000,
  very_long: Infinity,
} as const;

export async function openQuickEdit({
  doc,
  hideFields = [],
  showFields = [],
}: QuickEditOptions) {
  const { schemaName, name } = doc;
  if (!name) {
    throw new ValueError(t`Quick edit error: ${schemaName} entry has no name.`);
  }

  const currentQuery = router.currentRoute.value.query;
  if (
    currentQuery.edit &&
    currentQuery.schemaName === schemaName &&
    currentQuery.name === name
  ) {
    return;
  }

  const query = {
    ...currentQuery,
    edit: 1,
    name,
    schemaName,
    showFields,
    hideFields,
  };
  // New linked records need a history entry to return to their parent form.
  const replace = !!currentQuery.edit && !doc.notInserted;
  await router.push({ query, replace });
}

/** Desktop shows settings in a dialog, phones on a page (see the router). */
export async function openSettings(tab?: SettingsTab) {
  await routeTo({ path: '/settings', query: tab ? { tab } : {} });
}

export async function routeTo(route: RouteLocationRaw) {
  if (
    typeof route === 'string' &&
    route === router.currentRoute.value.fullPath
  ) {
    return;
  }

  return await router.push(route);
}

export function getFieldsGroupedByTabAndSection(
  schema: Schema,
  doc: FrappeDoc
): UIGroupedFields {
  const grouped: UIGroupedFields = new Map();
  for (const field of doc.getFormFields(schema?.fields ?? [])) {
    const tab = field.tab ?? 'Main';
    const section = field.section ?? 'Default';
    if (!grouped.has(tab)) {
      grouped.set(tab, new Map());
    }

    const tabbed = grouped.get(tab)!;
    if (!tabbed.has(section)) {
      tabbed.set(section, []);
    }

    if (field.meta || !isFieldShown(doc, field)) {
      continue;
    }

    tabbed.get(section)!.push(field);
  }

  // Delete empty tabs and sections
  for (const tkey of grouped.keys()) {
    const section = grouped.get(tkey);
    if (!section) {
      grouped.delete(tkey);
      continue;
    }

    for (const skey of section.keys()) {
      const fields = section.get(skey);
      if (!fields || !fields.length) {
        section.delete(skey);
      }
    }

    if (!section?.size) {
      grouped.delete(tkey);
    }
  }

  return grouped;
}

/** A form's tabs; the unnamed first one reads Details, as Desk's does, once app tabs join it. */
export function getTabOptions(
  grouped: UIGroupedFields | null | undefined
): { value: string; label: string }[] {
  return [...(grouped?.keys() ?? [])].map((value) => ({
    value,
    label: value === 'Main' ? t`Details` : value,
  }));
}

export function getFormRoute(schemaName: string, name: string): string {
  const route = getModel(schemaName)
    ?.getListViewSettings(fyo)
    ?.formRoute?.(name);

  if (typeof route === 'string') {
    return route;
  }

  // Names may hold any character, like the % of "GST 18%".
  return `/edit/${schemaName}/${encodeURIComponent(name)}`;
}

export function getPrintRoute(schemaName: string, name: string): string {
  return `/print/${schemaName}/${encodeURIComponent(name)}`;
}

export async function openNewDoc(schemaName: string, initData?: DocValueMap) {
  const doc = newFrappeDoc(schemaName, initData);
  await routeTo(getFormRoute(schemaName, doc.name!));
}

export async function isPrintable(schemaName: string) {
  const doctype = fyo.store.permissions?.doctypes[schemaName];
  if (!doctype) {
    return false;
  }

  const filters: Filter[] = [
    ['doc_type', '=', doctype],
    ['disabled', '=', 0],
  ];
  return (await getCount('Print Format', filters, [])) > 0;
}

export function toggleSidebar(value?: boolean) {
  if (typeof value !== 'boolean') {
    value = !showSidebar.value;
  }

  showSidebar.value = value;
}

export function focusOrSelectFormControl(
  doc: FrappeDoc,
  ref: unknown,
  shouldClear = true
) {
  if (!doc?.fyo) {
    return;
  }

  if (doc.schema.naming !== 'manual' || doc.inserted) {
    return;
  }

  if (!doc.fyo.isTemporaryName(doc.name ?? '', doc.schema)) {
    return;
  }

  if (Array.isArray(ref) && ref.length > 0) {
    ref = ref[0];
  }

  if (
    !ref ||
    typeof ref !== 'object' ||
    !assertIsType<Record<string, () => void>>(ref)
  ) {
    return;
  }

  if (!shouldClear && typeof ref?.select === 'function') {
    ref.select();
    return;
  }

  if (typeof ref?.clear === 'function') {
    ref.clear();
  }

  if (typeof ref?.focus === 'function') {
    ref.focus();
  }

  doc.name = '';
}

export async function selectTextFile(filters?: SelectFileOptions['filters']) {
  const options = {
    title: t`Select file`,
    filters,
  };
  const selectedFile = await selectFile(options);

  if (!selectedFile) {
    showToast({
      type: 'error',
      message: t`File selection failed`,
    });
    return {};
  }

  const text = new TextDecoder().decode(selectedFile.data);
  if (!text) {
    showToast({
      type: 'error',
      message: t`Empty file selected`,
    });

    return {};
  }

  return {
    text,
    filePath: selectedFile.name,
    name: selectedFile.name,
  };
}

export enum ShortcutKey {
  enter = 'enter',
  ctrl = 'ctrl',
  pmod = 'pmod',
  shift = 'shift',
  alt = 'alt',
  delete = 'delete',
  esc = 'esc',
}

export const printSizes = [
  'A0',
  'A1',
  'A2',
  'A3',
  'A4',
  'A5',
  'A6',
  'A7',
  'A8',
  'A9',
  'B0',
  'B1',
  'B2',
  'B3',
  'B4',
  'B5',
  'B6',
  'B7',
  'B8',
  'B9',
  'POS',
  'Letter',
  'Legal',
  'Executive',
  'C5E',
  'Comm10',
  'DLE',
  'Folio',
  'Ledger',
  'Tabloid',
  'Custom',
] as const;

export const paperSizeMap: Record<
  (typeof printSizes)[number],
  { width: number; height: number }
> = {
  A0: {
    width: 84.1,
    height: 118.9,
  },
  A1: {
    width: 59.4,
    height: 84.1,
  },
  A2: {
    width: 42,
    height: 59.4,
  },
  A3: {
    width: 29.7,
    height: 42,
  },
  A4: {
    width: 21,
    height: 29.7,
  },
  A5: {
    width: 14.8,
    height: 21,
  },
  A6: {
    width: 10.5,
    height: 14.8,
  },
  A7: {
    width: 7.4,
    height: 10.5,
  },
  A8: {
    width: 5.2,
    height: 7.4,
  },
  A9: {
    width: 3.7,
    height: 5.2,
  },
  B0: {
    width: 100,
    height: 141.4,
  },
  B1: {
    width: 70.7,
    height: 100,
  },
  B2: {
    width: 50,
    height: 70.7,
  },
  B3: {
    width: 35.3,
    height: 50,
  },
  B4: {
    width: 25,
    height: 35.3,
  },
  B5: {
    width: 17.6,
    height: 25,
  },
  B6: {
    width: 12.5,
    height: 17.6,
  },
  B7: {
    width: 8.8,
    height: 12.5,
  },
  B8: {
    width: 6.2,
    height: 8.8,
  },
  B9: {
    width: 4.4,
    height: 6.2,
  },
  POS: {
    width: 8,
    height: 22,
  },
  Letter: {
    width: 21.59,
    height: 27.94,
  },
  Legal: {
    width: 21.59,
    height: 35.56,
  },
  Executive: {
    width: 19.05,
    height: 25.4,
  },
  C5E: {
    width: 16.3,
    height: 22.9,
  },
  Comm10: {
    width: 10.5,
    height: 24.1,
  },
  DLE: {
    width: 11,
    height: 22,
  },
  Folio: {
    width: 21,
    height: 33,
  },
  Ledger: {
    width: 43.2,
    height: 27.9,
  },
  Tabloid: {
    width: 27.9,
    height: 43.2,
  },
  Custom: {
    width: -1,
    height: -1,
  },
};
