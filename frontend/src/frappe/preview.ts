import type { DocValue, DocValueMap } from 'fyo/core/types';
import { ConflictError } from 'fyo/utils/errors';
import { toRaw } from 'vue';
import * as api from './api';
import type { DocValues } from './api';
import {
  areDocValuesEqual,
  isDocValueTruthy,
  setChildDocIdx,
} from './docValues';
import type { FrappeDoc } from './document';
import { toDocValue } from './values';

/** Runs a document's preview later; the returned function cancels it. */
export type PreviewScheduler = (preview: () => void) => () => void;

/** Previews once edits pause, so filled values follow the user without a request per keystroke. */
export const afterPause: PreviewScheduler = (preview) => {
  const timer = setTimeout(preview, 300);
  return () => clearTimeout(timer);
};

let previewScheduler = afterPause;

/** Documents whose open form shows a failed preview itself. */
const formDocs = new WeakSet<FrappeDoc>();

/** Marks a document's form as showing its failed previews, or no longer. */
export function setFormShowsPreviewErrors(doc: FrappeDoc, shows: boolean) {
  if (shows) {
    formDocs.add(toRaw(doc));
  } else {
    formDocs.delete(toRaw(doc));
  }
}

/** Sets when a scheduled preview runs; node tests run one only when they ask. */
export function setPreviewScheduler(scheduler: PreviewScheduler) {
  previewScheduler = scheduler;
}

/**
 * A document's preview: what it sends the server, when, and what it keeps
 * of the answer. Each document and row has one. Its methods take the
 * document rather than keep it, as a kept document would be the raw one,
 * whose changes Vue does not see.
 */
export class PreviewTracker {
  /** Fields the last preview filled; the next preview fills them again until the user edits one. */
  serverFilled = new Set<string>();
  /** Fields edited since the server last answered a preview; it fills again what follows from them. */
  changed = new Set<string>();
  /** Rows edited since the server last answered a preview. */
  rows = new Set<FrappeDoc>();
  /** An edit's fills are not back from the server yet. */
  isDue = false;
  /** The last preview started; it settles without throwing, as its caller reports a failure. */
  previewing?: Promise<void>;
  /** The message of the last preview, when it failed; the next edit clears it. */
  error?: string;
  /** Counts the times the saved values replaced the edited ones; see `stamp`. */
  generation = 0;
  cancelScheduled?: () => void;
  /** The changes that previews wait for; see `hold`. */
  holds = new Set<Promise<void>>();

  /** The server has not yet worked out the values of the last edit, and no preview failed since. */
  get isCalculating(): boolean {
    return this.isDue && !this.error;
  }

  /** Whether the last preview failed after an edit of `row`, so its calculated values are unknown. */
  isRowFailed(row: FrappeDoc): boolean {
    return !!this.error && this.rows.has(toRaw(row));
  }

  /** The user edited a field, whose value the server now keeps. */
  noteEdit(fieldname: string) {
    this.changed.add(fieldname);
    this.serverFilled.delete(fieldname);
  }

  noteRowEdit(row: FrappeDoc) {
    this.rows.add(toRaw(row));
  }

  /** The value is the user's: previews send it, so the server keeps it. */
  keepUserValue(fieldname: string) {
    this.serverFilled.delete(fieldname);
  }

  /** Gives back, when called, the edits noted and the fields left to the server as they are now. */
  saveState(): () => void {
    const changed = new Set(this.changed);
    const serverFilled = new Set(this.serverFilled);
    return () => {
      this.changed = changed;
      this.serverFilled = serverFilled;
    };
  }

  /** See `FrappeDoc.leaveToServer`. */
  leaveToServer(doc: FrappeDoc, fieldnames: string[]) {
    for (const fieldname of fieldnames) {
      this.serverFilled.add(fieldname);
      if (!doc.isPreviewed) {
        doc[fieldname] = null;
      }
    }
  }

  /** The saved values are the server's own; no edit waits for a preview, and none failed. */
  forgetSaved() {
    this.generation += 1;
    this.unschedule();
    this.isDue = false;
    this.error = undefined;
    this.serverFilled.clear();
    this.changed.clear();
  }

  /** Previews once edits pause, as the scheduler times it. */
  schedule(doc: FrappeDoc) {
    this.unschedule();
    if (!doc.previewMethod || !doc.canEdit || !doc.dirty) {
      return;
    }

    this.isDue = true;
    this.error = undefined;
    this.arm(doc);
  }

  /** See `FrappeDoc.previewSaved`. */
  previewSaved(doc: FrappeDoc): Promise<void> {
    if (!doc.previewMethod || !doc.canEdit) {
      return Promise.resolve();
    }

    this.isDue = true;
    this.error = undefined;
    return this.start(doc);
  }

  /** Sets the timer; one that goes off during a hold sets it again, as the held change may yet be undone. */
  arm(doc: FrappeDoc) {
    this.cancelScheduled = previewScheduler(() => {
      if (this.holds.size) {
        this.arm(doc);
      } else {
        void doc.startPreview();
      }
    });
  }

  unschedule() {
    this.cancelScheduled?.();
    this.cancelScheduled = undefined;
  }

  /** See `FrappeDoc.holdPreviews`. */
  async hold<T>(change: () => Promise<T>): Promise<T> {
    let release!: () => void;
    const held = new Promise<void>((resolve) => (release = resolve));
    this.holds.add(held);
    try {
      return await change();
    } finally {
      this.holds.delete(held);
      release();
    }
  }

  /** Previews now; a failure shows as a toast, unless the document's form shows it or it is stale. Never rejects. */
  async start(doc: FrappeDoc): Promise<void> {
    const stamp = this.stamp(doc);
    try {
      await doc.preview();
    } catch (error) {
      if (stamp === this.stamp(doc) && !formDocs.has(toRaw(doc))) {
        void showPreviewError(error);
      }
    }
  }

  /**
   * Resolves once no preview runs or waits, counting those started meanwhile;
   * a scheduled one runs now. A failed one, which may have been another
   * caller's, runs once more, and rejects if it fails again.
   */
  async whenFilled(doc: FrappeDoc) {
    let isRetried = false;
    for (;;) {
      const previewing = this.previewing;
      await previewing;
      const isRetry: boolean = !!this.error && !isRetried;
      if (this.cancelScheduled || isRetry) {
        isRetried ||= isRetry;
        await doc.preview();
      } else if (previewing === this.previewing) {
        return;
      }
    }
  }

  /** A save waits for a running preview, then takes the fills of the last edit and of missing values. */
  async beforeSave(doc: FrappeDoc) {
    await this.previewing;
    if (doc.previewMethod && (this.isDue || doc.hasMissingValues)) {
      await doc.preview();
    }
  }

  /** See `FrappeDoc.preview`. */
  async preview(doc: FrappeDoc, kwargs?: Record<string, unknown>) {
    while (this.holds.size) {
      await Promise.all(this.holds);
    }

    await this.previewHeld(doc, kwargs);
  }

  /**
   * See `FrappeDoc.previewHeldEdit`. An edit's preview goes to the server
   * whatever the client thinks, and a document changed elsewhere fails it,
   * so the server's refusals reach the edit.
   */
  async previewHeld(
    doc: FrappeDoc,
    kwargs?: Record<string, unknown>,
    isEdit = false
  ) {
    this.unschedule();
    if (!doc.previewMethod || (!doc.canEdit && !isEdit)) {
      return;
    }

    const stamp = this.stamp(doc);
    const previewing = this.previewAndApply(doc, kwargs, isEdit);
    this.previewing = previewing.catch(() => undefined);
    try {
      await previewing;
      if (stamp === this.stamp(doc)) {
        this.error = undefined;
      }
    } catch (error) {
      // An edit since the preview started previews again, so only the last failure shows.
      if (stamp === this.stamp(doc)) {
        this.error = error instanceof Error ? error.message : String(error);
      }

      throw error;
    }
  }

  /** What a preview started now previews; an edit or a load or save after it makes its answer stale. */
  stamp(doc: FrappeDoc): string {
    return `${doc._edits}.${this.generation}`;
  }

  async previewAndApply(
    doc: FrappeDoc,
    kwargs?: Record<string, unknown>,
    isEdit = false
  ) {
    const stamp = this.stamp(doc);
    const document = doc.getMethodDocument({
      keepRowNames: true,
      clearServerFilled: true,
    });
    const changed = this.getChanged(doc);
    const previewed = await fetchPreview(
      doc,
      document,
      { changed, ...kwargs },
      isEdit
    );
    // A saved document takes only the preview asked for it.
    if (stamp !== this.stamp(doc) || !(doc.dirty || this.isDue)) {
      return;
    }

    this.isDue = false;
    this.rows.clear();
    doc._getDocAndRows().forEach((d) => d._preview.changed.clear());

    if (previewed) {
      doc.applyPreview(doc.toDocValues(previewed));
    }
  }

  /** The fields edited since the last preview: the document's own, and a row's as `table.row.field`. */
  getChanged(doc: FrappeDoc): string[] {
    const rowFields = doc
      ._getDocAndRows()
      .slice(1)
      .flatMap((row) =>
        [...row._preview.changed].map(
          (fieldname) => `${row.parentFieldname!}.${row.name!}.${fieldname}`
        )
      );
    return [...this.changed, ...rowFields];
  }

  /** See `FrappeDoc.applyPreview`. */
  applyValues(doc: FrappeDoc, previewed: DocValueMap) {
    for (const field of doc.schema.fields) {
      const { fieldname } = field;
      if (field.meta || field.clientOnly || fieldname === 'name') {
        continue;
      }

      if (field.fieldtype === 'Table') {
        const rows = previewed[fieldname] as DocValueMap[] | undefined;
        if (rows) {
          applyPreviewRows(doc, fieldname, rows);
        }

        continue;
      }

      // Frappe leaves empty values out of the documents it sends.
      const value = previewed[fieldname] ?? toDocValue(null, field, doc.fyo);
      if (!areDocValuesEqual(value as DocValue, doc[fieldname] as DocValue)) {
        this.rememberFilled(doc, fieldname);
        doc[fieldname] = value;
      }
    }
  }

  /** A value the server filled: one it was sent empty. */
  rememberFilled(doc: FrappeDoc, fieldname: string) {
    const sent = doc[fieldname] as DocValue;
    if (this.serverFilled.has(fieldname) || !isDocValueTruthy(sent)) {
      this.serverFilled.add(fieldname);
    }
  }
}

/**
 * The server's preview, or none for a document changed elsewhere, which only
 * its save reports; an edit's preview fails for it instead.
 */
async function fetchPreview(
  doc: FrappeDoc,
  document: DocValues,
  kwargs?: Record<string, unknown>,
  isEdit = false
): Promise<DocValues | undefined> {
  try {
    return await api.runDocMethod(doc.previewMethod!, document, kwargs);
  } catch (error) {
    if (error instanceof ConflictError && !isEdit) {
      return;
    }

    throw error;
  }
}

/** Rows as the server returned them: sent rows by name, and any rows it added. */
function applyPreviewRows(
  doc: FrappeDoc,
  fieldname: string,
  previewedRows: DocValueMap[]
) {
  const rows = (doc[fieldname] ?? []) as FrappeDoc[];
  const nextRows = previewedRows.map((values) => {
    const row = rows.find(({ name }) => name === values.name);
    if (!row) {
      return getPreviewRow(doc, fieldname, values);
    }

    row.applyPreview(values);
    return row;
  });
  setChildDocIdx(nextRows);
  doc[fieldname] = nextRows;
}

/**
 * A row the server added. A company row's values stay the server's to
 * refill, as a document field's do, until the user edits them.
 */
function getPreviewRow(
  doc: FrappeDoc,
  fieldname: string,
  values: DocValueMap
): FrappeDoc {
  const isCompanyRow = doc.schema.fields.some(
    ({ companyTable }) => companyTable === fieldname
  );
  if (!isCompanyRow) {
    return doc._getChildDoc({ ...values, name: undefined }, fieldname);
  }

  const row = doc._getChildDoc({}, fieldname);
  row.applyPreview(values);
  return row;
}

async function showPreviewError(error: unknown) {
  const { showToast } = await import('src/utils/interactive');
  const message = error instanceof Error ? error.message : String(error);
  showToast({ type: 'error', message });
}
