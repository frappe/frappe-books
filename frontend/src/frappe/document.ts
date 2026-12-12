import type { Fyo } from 'fyo';
import type { DocValue, DocValueMap } from 'fyo/core/types';
import {
  areDocValuesEqual,
  getFieldDefault,
  getPreDefaultValues,
  isDocValueTruthy,
  setChildDocIdx,
} from './docValues';
import type {
  Action,
  ChangeArg,
  CurrenciesMap,
  DocumentActionWarning,
  EmptyMessageMap,
  FiltersMap,
  HiddenMap,
  ListViewSettings,
  ListsMap,
  ReadOnlyMap,
  RequiredMap,
  TreeViewSettings,
  ValidationMap,
} from 'fyo/model/types';
import { validateOptions } from './validation';
import {
  ConflictError,
  MandatoryError,
  ValidationError,
  ValueError,
} from 'fyo/utils/errors';
import { isPesa } from 'fyo/utils';
import Observable from 'fyo/utils/observable';
import type { DocPermission, DocPermissionMap } from 'fyo/utils/permissions';
import {
  FieldTypeEnum,
  type Field,
  type Schema,
  type TargetField,
} from 'schemas/types';
import { getIsNullOrUndef, getMapFromList, getRandomString } from 'utils';
import type { LinkedDoc } from 'utils/db/types';
import { markRaw, reactive } from 'vue';
import * as api from './api';
import type { DocValues } from './api';
import type { EvalDoc } from './dependsOn';
import { getDocType } from './doctypes';
import { forgetFrappeDoc, newFrappeDoc } from './documents';
import {
  getFieldState,
  getMissingFields,
  getMissingMessage,
  type FieldState,
} from './fieldState';
import { getNamingField, type Presentation } from './schema';
import { toDocValue, toDocValues, toFrappeValue } from './values';

/** Runs a document's preview later; the returned function cancels it. */
export type PreviewScheduler = (preview: () => void) => () => void;

/** A warning the submit prompt shows first; a Yes runs `accept` and goes on. */
export type SubmitWarning = {
  title: string;
  detail: string[];
  accept: () => Promise<unknown>;
};

/** Previews once edits pause, so filled values follow the user without a request per keystroke. */
export const afterPause: PreviewScheduler = (preview) => {
  const timer = setTimeout(preview, 300);
  return () => clearTimeout(timer);
};

let previewScheduler = afterPause;

/**
 * What hears of an action the server committed: the observer's `event`, the
 * document's listeners of `after`, and its model hook of that name where
 * `runsHook`; accounting hooks run on the server.
 */
const AFTER_ACTION = {
  save: { event: 'sync', after: 'afterSync', runsHook: true },
  submit: { event: 'submit', after: 'afterSubmit', runsHook: false },
  cancel: { event: 'cancel', after: 'afterCancel', runsHook: false },
  delete: { event: 'delete', after: 'afterDelete', runsHook: true },
} as const;

/** Sets when a scheduled preview runs; node tests run one only when they ask. */
export function setPreviewScheduler(scheduler: PreviewScheduler) {
  previewScheduler = scheduler;
}

/**
 * A document a form edits, as Frappe serves it: its values, unsaved edits,
 * rights and save lifecycle. Its fields are the DocType's, it loads and saves
 * the whole document over /api/v2, and the server fills and checks its
 * values. A model that extends it only adds how /books presents it.
 */
export class FrappeDoc extends Observable<DocValue | FrappeDoc[]> {
  /** The Frappe DocType the model shows, e.g. `Books Item`. */
  static doctype = '';
  static presentation: Presentation = { label: '' };
  /** A whitelisted method that fills what a save would; previewed while the user edits. */
  static previewMethod?: string;
  /** The models of a table's rows by table fieldname; other rows are plain `FrappeDoc`s. */
  static rowModels: Record<string, typeof FrappeDoc> = {};
  /** Fields whose default the server decides, like one that follows a setting; see `leaveToServer`. */
  static serverDefaults: string[] = [];

  static lists: ListsMap = {};
  static filters: FiltersMap = {};
  /** Filters whose values a record created from the link's Create option takes. */
  static createFilters: FiltersMap = {};
  static emptyMessages: EmptyMessageMap = {};

  static getListViewSettings(_fyo: Fyo): ListViewSettings {
    return {};
  }

  static getTreeSettings(_fyo: Fyo): TreeViewSettings | void {
    return;
  }

  static getActions(_fyo: Fyo): Action[] {
    return [];
  }

  name?: string;
  schema: Readonly<Schema>;
  fyo: Fyo;
  fieldMap: Record<string, Field>;

  /** A row's place in its table, and the document and table it is in. */
  idx?: number;
  parentdoc?: FrappeDoc;
  parentFieldname?: string;

  /** The server's rights on this saved document; unset until a form loads them. */
  docPermissions?: DocPermissionMap;
  _dirty = true;
  _notInserted = true;
  /** The name is the one /books made up for the new document, not one the user gave. */
  _temporaryName = false;
  _syncPromise?: Promise<FrappeDoc>;

  /** Rows the server holds; other rows are new and saved without their client names. */
  _savedRows = new Set<string>();
  /** The values as last loaded or saved. */
  _savedValues: DocValueMap = {};
  /** Fields the last preview filled; the next preview fills them again until the user edits one. */
  _serverFilled = new Set<string>();
  _cancelScheduledPreview?: () => void;
  /** The last preview started; it settles without throwing, as its caller reports a failure. */
  _previewing?: Promise<void>;
  /** An edit's fills are not back from the server yet. */
  _isPreviewDue = false;
  /** Settles once a change that previews wait for is done; see `holdPreviews`. */
  _heldPreviews?: Promise<void>;
  /** Fields edited since the server last answered a preview; it fills again what follows from them. */
  _changedSincePreview = new Set<string>();
  _edits = 0;

  validations: ValidationMap = {};
  required: RequiredMap = {};
  hidden: HiddenMap = {};
  readOnly: ReadOnlyMap = {};
  getCurrencies: CurrenciesMap = {};

  constructor(schema: Schema, data: DocValueMap, fyo: Fyo) {
    super();
    this.fyo = markRaw(fyo);
    this.schema = schema;
    this.fieldMap = getMapFromList(schema.fields, 'fieldname');

    if (this.schema.isSingle) {
      this.name = this.schemaName;
    }

    this._setDefaults();
    this._setValuesWithoutChecks(data);
    return reactive(this) as FrappeDoc;
  }

  get schemaName(): string {
    return this.schema.name;
  }

  get doctype(): string {
    return getDocType(this.schemaName).doctype;
  }

  /** The name Frappe knows the document by; a single's is its doctype. */
  get frappeName(): string {
    return this.schema.isSingle ? this.doctype : this.name!;
  }

  get notInserted(): boolean {
    return this._notInserted;
  }

  get inserted(): boolean {
    return !this._notInserted;
  }

  get hasTemporaryName(): boolean {
    return this._temporaryName;
  }

  /** A name the user types is theirs, even the temporary one shown. */
  keepTypedName() {
    this._temporaryName = false;
  }

  get tableFields(): TargetField[] {
    return this.schema.fields.filter(
      (f) => f.fieldtype === FieldTypeEnum.Table
    ) as TargetField[];
  }

  get dirty() {
    return this._dirty;
  }

  get submitted(): boolean {
    return Number(this.docstatus ?? 0) > 0;
  }

  get cancelled(): boolean {
    return this.docstatus === 2;
  }

  get previewMethod(): string | undefined {
    return (this.constructor as typeof FrappeDoc).previewMethod;
  }

  get namingField(): string | undefined {
    return getNamingField(getDocType(this.schemaName).meta);
  }

  /** What a form of the document is headed by. */
  get formTitle(): string {
    return this.name ?? '';
  }

  /** The kind of record the user sees, such as Customer for a customer party. */
  get typeLabel(): string {
    return this.schema.label || this.schemaName;
  }

  /** What else a submit does, which the submit prompt tells. */
  get submitNote(): string | undefined {
    return undefined;
  }

  /** A warning the user answers before a submit, if any. */
  getSubmitWarning(): Promise<SubmitWarning | undefined> {
    return Promise.resolve(undefined);
  }

  get quickEditFields() {
    let fieldnames = this.schema.quickEditFields;

    if (fieldnames === undefined) {
      fieldnames = [];
    }

    if (fieldnames.length === 0 && this.fieldMap['name']) {
      fieldnames = ['name'];
    }

    return fieldnames.map((f) => this.fieldMap[f]);
  }

  /** The fields a form shows, in order. Models override it to label fields by value. */
  getFormFields(fields: Field[]): Field[] {
    return fields;
  }

  get isSubmitted() {
    return !!this.submitted && !this.cancelled;
  }

  get isCancelled() {
    return !!this.submitted && !!this.cancelled;
  }

  get isSyncing() {
    return !!this._syncPromise;
  }

  get canDelete() {
    if (this.notInserted || !this.can('delete')) {
      return false;
    }

    if (this.schema.isSingle || this.schema.isChild) {
      return false;
    }

    return !this.schema.isSubmittable || !this.isSubmitted;
  }

  get canEdit(): boolean {
    if (this.schema.isSubmittable && (this.submitted || this.cancelled)) {
      return false;
    }

    return this.canWrite;
  }

  get canSave() {
    const isSubmittable = this.schema.isSubmittable;
    if (isSubmittable && (!!this.submitted || !!this.cancelled)) {
      return false;
    }

    if (!this.dirty || this.schema.isChild) {
      return false;
    }

    return this.canWrite;
  }

  get canSubmit() {
    if (!this.schema.isSubmittable || !this.can('submit')) {
      return false;
    }

    if (this.dirty || this.notInserted) {
      return false;
    }

    return !this.submitted && !this.cancelled;
  }

  get canCancel() {
    if (!this.schema.isSubmittable || !this.can('cancel')) {
      return false;
    }

    if (this.dirty || this.notInserted) {
      return false;
    }

    return !this.cancelled && !!this.submitted;
  }

  /** Create for a new document and write for a saved one or a single. */
  get canWrite(): boolean {
    if (this.schema.isChild) {
      // A row is saved with its parent; a detached row is never saved.
      return this.parentdoc?.canWrite ?? true;
    }

    // Frappe lists singles under can_write, never can_create.
    const isNew = this.notInserted && !this.schema.isSingle;
    return this.can(isNew ? 'create' : 'write');
  }

  /** Rights on a saved document come from the server when loaded, else from the schema. */
  can(permission: DocPermission): boolean {
    if (this.docPermissions && this.inserted) {
      return !!this.docPermissions[permission];
    }

    return this.fyo.can(this.schemaName, permission);
  }

  /** Whether a field is hidden, read only or required now, in the order `fieldState.ts` gives. */
  getFieldState(field: Field): FieldState {
    return getFieldState(this, field);
  }

  /** The required fields that are empty, which a save refuses. */
  get missingFields(): Field[] {
    return getMissingFields(this);
  }

  /** Whether a field's value differs from the one last loaded or saved. */
  isChanged(fieldname: string): boolean {
    const saved = this._savedValues[fieldname] as DocValue;
    return !areDocValuesEqual(this[fieldname] as DocValue, saved);
  }

  /** A field's saved value as form conditions read it. */
  _getSavedFrappeValue(fieldname: string): unknown {
    const value = this._savedValues[fieldname] as DocValue;
    const field = this.fieldMap[fieldname];
    return getIsNullOrUndef(value)
      ? null
      : toFrappeValue(value, field, this.fyo);
  }

  /** The values Frappe's form conditions read; amounts are numbers there. */
  getEvalDoc(): EvalDoc {
    const values = this.getFrappeValues({ keepRowNames: true });
    for (const { fieldname, fieldtype } of this.schema.fields) {
      if (fieldtype === 'Currency' && fieldname in values) {
        values[fieldname] = Number(values[fieldname]);
      }
    }

    const docstatus = this.docstatus ?? 0;
    const __islocal = this.notInserted ? 1 : 0;
    return { ...values, name: this.name, docstatus, __islocal };
  }

  /** The document as Frappe takes it; new rows go without their client names. */
  getFrappeValues(options: FrappeValueOptions = {}): DocValues {
    const values: DocValues = {};
    for (const field of this.schema.fields) {
      if (
        field.meta ||
        (options.clearServerFilled && this._serverFilled.has(field.fieldname))
      ) {
        continue;
      }

      values[field.fieldname] = this._getFrappeValue(field, options);
    }

    return values;
  }

  _getFrappeValue(field: Field, options: FrappeValueOptions): unknown {
    const value = this[field.fieldname];
    if (field.fieldtype !== 'Table') {
      return toFrappeValue(value as DocValue, field, this.fyo);
    }

    return ((value ?? []) as FrappeDoc[]).map((row) => {
      const rowValues = row.getFrappeValues(options);
      const isKnown = options.keepRowNames || this._savedRows.has(row.name!);
      return isKnown ? { ...rowValues, name: row.name } : rowValues;
    });
  }

  /**
   * The document a controller method runs on, with what Frappe checks it by:
   * its docstatus and `modified`, and the `creation` and `owner` a saved
   * document may not change.
   */
  getMethodDocument(options: FrappeValueOptions = {}): DocValues {
    const values = this.getFrappeValues(options);
    // Frappe refuses a saved copy whose modified time is stale, or whose status, creation or owner changed.
    const saved = this.notInserted
      ? { __islocal: 1 }
      : {
          name: this.frappeName,
          modified: this.modified,
          docstatus: this.docstatus ?? 0,
          creation: this.creation,
          owner: this.owner,
        };
    return { ...values, ...saved, doctype: this.doctype };
  }

  toDocValues(values: DocValues): DocValueMap {
    return toDocValues(this.schema, values, this.fyo, (target) => {
      return getDocType(target).schema;
    });
  }

  _setValuesWithoutChecks(data: DocValueMap) {
    for (const field of this.schema.fields) {
      const { fieldname, fieldtype } = field;
      const value = data[field.fieldname];

      if (Array.isArray(value)) {
        for (const row of value) {
          this.push(fieldname, row as FrappeDoc | DocValueMap);
        }
      } else if (
        fieldtype === FieldTypeEnum.Currency &&
        typeof value === 'number'
      ) {
        this[fieldname] = this.fyo.pesa(value);
      } else if (value !== undefined) {
        this[fieldname] = value;
      } else {
        this[fieldname] = this[fieldname] ?? null;
      }

      if (field.fieldtype === FieldTypeEnum.Table && !this[fieldname]) {
        this[fieldname] = [];
      }
    }
  }

  _setDirty(value: boolean) {
    this._dirty = value;
    if (this.schema.isChild && this.parentdoc) {
      this.parentdoc._dirty = value;
    }
  }

  // set value and trigger change
  async set(
    fieldname: string | DocValueMap,
    value?: DocValue | FrappeDoc[] | DocValueMap[]
  ): Promise<boolean> {
    if (typeof fieldname === 'object') {
      return await this.setMultiple(fieldname);
    }

    if (!this._canSet(fieldname, value)) {
      return false;
    }

    this._setDirty(true);
    if (Array.isArray(value)) {
      for (const row of value) {
        this.push(fieldname, row);
      }
    } else {
      const field = this.fieldMap[fieldname];
      await this._validateField(field, value);
      this[fieldname] = value;
    }

    // always run applyChange from the parentdoc
    if (this.schema.isChild && this.parentdoc) {
      await this._applyChange(fieldname);
      await this.parentdoc._applyChange(this.parentFieldname as string);
    } else {
      await this._applyChange(fieldname);
    }

    return true;
  }

  async setMultiple(docValueMap: DocValueMap): Promise<boolean> {
    let hasSet = false;
    for (const fieldname in docValueMap) {
      const isSet = await this.set(
        fieldname,
        docValueMap[fieldname] as DocValue | FrappeDoc[]
      );
      hasSet ||= isSet;
    }

    return hasSet;
  }

  _canSet(
    fieldname: string,
    value?: DocValue | FrappeDoc[] | DocValueMap[]
  ): boolean {
    if (value === undefined || this.fieldMap[fieldname] === undefined) {
      return false;
    }

    const currentValue = this.get(fieldname);
    if (currentValue === undefined) {
      return true;
    }

    return !areDocValuesEqual(currentValue as DocValue, value as DocValue);
  }

  /** Counts edits as they start, so a preview sent before one is dropped. */
  async _applyChange(changedFieldname: string): Promise<boolean> {
    this._edits += 1;
    await this.trigger('change', {
      doc: this,
      changed: changedFieldname,
    });

    return true;
  }

  refreshSchema(schemaName: string) {
    if (this.schemaName === schemaName) {
      const previousFields = this.fieldMap;
      this.schema = getDocType(schemaName).schema;
      this.fieldMap = getMapFromList(this.schema.fields, 'fieldname');
      // Preserve entered values when a customization changes the definition.
      this._setDefaults(
        this.schema.fields.filter((field) => !previousFields[field.fieldname])
      );
    }

    for (const field of this.tableFields) {
      const rows = (this[field.fieldname] as FrappeDoc[] | undefined) ?? [];
      for (const row of rows) {
        row.refreshSchema(schemaName);
      }
    }
  }

  _setDefaults(fields = this.schema.fields) {
    for (const field of fields) {
      let defaultValue: DocValue | FrappeDoc[] = getPreDefaultValues(
        field.fieldtype,
        this.fyo
      );

      if (field.default !== undefined) {
        defaultValue = getFieldDefault(field) as DocValue;
      }

      if (field.fieldtype === FieldTypeEnum.Currency && !isPesa(defaultValue)) {
        defaultValue = this.fyo.pesa(defaultValue as string | number);
      }

      this[field.fieldname] = defaultValue;
    }
  }

  async remove(fieldname: string, idx: number) {
    const childDocs = ((this[fieldname] ?? []) as FrappeDoc[]).filter(
      (row, i) => row.idx !== idx || i !== idx
    );

    setChildDocIdx(childDocs);
    this[fieldname] = childDocs;
    this._setDirty(true);
    return await this._applyChange(fieldname);
  }

  async append(fieldname: string, docValueMap: DocValueMap = {}) {
    this.push(fieldname, docValueMap);
    this._setDirty(true);
    return await this._applyChange(fieldname);
  }

  push(fieldname: string, docValueMap: FrappeDoc | DocValueMap = {}) {
    const childDocs = [
      (this[fieldname] ?? []) as FrappeDoc[],
      this._getChildDoc(docValueMap, fieldname),
    ].flat();

    setChildDocIdx(childDocs);
    this[fieldname] = childDocs;
  }

  /** A row of the table `fieldname`, made from its values. */
  _getChildDoc(values: FrappeDoc | DocValueMap, fieldname: string): FrappeDoc {
    if (values instanceof FrappeDoc) {
      values.parentdoc ??= this;
      return values;
    }

    const table = getDocType(this.schemaName).tables[fieldname];
    if (!table) {
      throw new ValueError(`${this.schemaName} has no table ${fieldname}`);
    }

    const row = new table.Model(
      table.schema,
      { ...values, name: values.name ?? getRandomString() },
      this.fyo
    );
    row.parentdoc = this;
    row.parentFieldname = fieldname;
    return row;
  }

  async _validateSync() {
    this._validateMandatory();
    await this._validateFields();
  }

  _validateMandatory() {
    const missing = this._getDocAndRows()
      .map((doc) => getMissingMessage(doc))
      .filter(Boolean);

    if (missing.length > 0) {
      const fields = missing.join('\n');
      throw new MandatoryError(this.fyo.t`Value missing for ${fields}`);
    }
  }

  /** The document and the rows of its tables. */
  _getDocAndRows(): FrappeDoc[] {
    const rows = this.tableFields.flatMap(
      ({ fieldname }) => (this[fieldname] ?? []) as FrappeDoc[]
    );
    return [this, ...rows];
  }

  async _validateFields() {
    for (const field of this.schema.fields) {
      if (field.fieldtype === FieldTypeEnum.Table) {
        continue;
      }

      const value = this.get(field.fieldname) as DocValue;
      await this._validateField(field, value);
    }
  }

  async _validateField(field: Field, value: DocValue) {
    const isEmpty = getIsNullOrUndef(value);
    if (isEmpty && this.getFieldState(field).required) {
      throw new ValidationError(this.fyo.t`${field.label} is required`);
    }

    if (isEmpty) {
      return;
    }

    if (
      field.fieldtype === FieldTypeEnum.Select ||
      field.fieldtype === FieldTypeEnum.AutoComplete
    ) {
      validateOptions(field, value as string, this);
    }

    // The controller's checks run before Frappe's, as on the server.
    await this.validations[field.fieldname]?.(value);
    this._validateNonNegative(field, value);
  }

  /** Frappe refuses a negative value of a non-negative field on save; shown here at the field. */
  _validateNonNegative(field: Field, value: DocValue) {
    const number = isPesa(value) ? value.float : value;
    const minvalue = 'minvalue' in field ? field.minvalue : undefined;
    if (minvalue === 0 && typeof number === 'number' && number < 0) {
      throw new ValidationError(
        this.fyo
          .t`Value cannot be negative for ${this.doctype}: ${field.label}`
      );
    }
  }

  async load() {
    if (this.name === undefined) {
      return;
    }

    await this._setLoadedValues(await this._fetchSaved());
  }

  /** Reloads a saved, unedited doc so it shows changes made elsewhere. */
  async refresh() {
    if (!this.canRefresh) {
      return;
    }

    const data = await this._fetchSaved();
    // Edits made while fetching win.
    if (this.canRefresh) {
      await this._setLoadedValues(data);
    }
  }

  get canRefresh() {
    return !this.notInserted && !this.dirty && !this.isSyncing;
  }

  /** The saved document's values. */
  async _fetchSaved(): Promise<DocValueMap> {
    return this.toDocValues(
      await api.getDocument(this.doctype, this.frappeName)
    );
  }

  async _setLoadedValues(data: DocValueMap) {
    await this._syncValues(data);
    this._setDirty(false);
    this._notInserted = false;
    this._changedSincePreview.clear();
    this._rememberSavedRows();
  }

  async _syncValues(
    data: DocValueMap,
    savedAction?: DocumentActionWarning['action']
  ) {
    this._clearValues();
    this._setValuesWithoutChecks(data);
    this._temporaryName = false;
    this._savedValues = data;
    this._dirty = false;
    const change = { doc: this };
    if (!savedAction) {
      this.trigger('change', change);
      return;
    }

    this._notInserted = false;
    const errors: unknown[] = [];
    try {
      await this.change(change);
    } catch (error) {
      errors.push(error);
    }
    errors.push(...(await super.triggerSafely('change', change)));
    if (errors.length) {
      this.fyo.reportDocumentActionWarning(this, savedAction, errors);
    }
  }

  _clearValues() {
    for (const { fieldname } of this.schema.fields) {
      this[fieldname] = null;
    }

    this._dirty = true;
    this._notInserted = true;
  }

  _setChildDocsIdx() {
    for (const field of this.tableFields) {
      const childDocs = (this.get(field.fieldname) as FrappeDoc[]) ?? [];
      setChildDocIdx(childDocs);
    }
  }

  async _preSync() {
    this._setChildDocsIdx();
    await this._validateSync();
    await this.trigger('validate');
  }

  /** Saves the doc; a save already in progress is returned instead of starting another. */
  async sync(): Promise<FrappeDoc> {
    this._syncPromise ??= this._sync().finally(() => {
      this._syncPromise = undefined;
    });
    return await this._syncPromise;
  }

  async _sync(): Promise<FrappeDoc> {
    await this.trigger('beforeSync');
    const doc = this.notInserted ? await this._insert() : await this._update();
    this._notInserted = false;
    await this._notifyAfterAction('save');
    return doc;
  }

  async _insert() {
    await this._preSync();
    const { insertValues } = (this.constructor as typeof FrappeDoc)
      .presentation;
    const values = { ...insertValues, ...this.getFrappeValues() };
    // Frappe keeps a name it is sent, so only a name the user gives goes with
    // the document; without one, the server asks for it.
    if (this.schema.naming !== 'manual' || this._temporaryName) {
      delete values.name;
    }

    // A single always exists; a new copy of it replaces its values.
    const saved = this.schema.isSingle
      ? await api.updateDocument(this.doctype, this.frappeName, values)
      : await api.insertDocument(this.doctype, values);
    await this._setSaved(saved);
    return this;
  }

  async _update() {
    await this._preSync();
    const values = { ...this.getFrappeValues(), modified: this.modified };
    const saved = await api.updateDocument(
      this.doctype,
      this.frappeName,
      values
    );
    await this._setSaved(saved);
    return this;
  }

  async _setSaved(
    values: DocValues,
    action: DocumentActionWarning['action'] = 'save'
  ) {
    this._unschedulePreview();
    this._isPreviewDue = false;
    this._serverFilled.clear();
    this._changedSincePreview.clear();
    await this._syncValues(this.toDocValues(values), action);
    this._rememberSavedRows();
  }

  _rememberSavedRows() {
    this._savedRows = new Set(
      this.tableFields.flatMap(({ fieldname }) =>
        ((this[fieldname] ?? []) as FrappeDoc[]).map((row) => row.name!)
      )
    );
  }

  /** Updates the interface after the server committed `action`; a failure there only warns. */
  async _notifyAfterAction(action: DocumentActionWarning['action']) {
    const { event, after, runsHook } = AFTER_ACTION[action];
    const errors: unknown[] = [];
    if (runsHook) {
      try {
        await (this[after] as () => Promise<void>)();
      } catch (error) {
        errors.push(error);
      }
    }
    errors.push(...(await super.triggerSafely(after)));
    errors.push(
      ...(await this.fyo.observer.triggerSafely(
        `${event}:${this.schemaName}`,
        this.name
      ))
    );
    if (errors.length) {
      this.fyo.reportDocumentActionWarning(this, action, errors);
    }
  }

  async submit() {
    if (!this.schema.isSubmittable || this.submitted || this.cancelled) {
      return;
    }

    const document = this.getMethodDocument();
    await this._setSaved(await api.runDocMethod('submit', document), 'submit');
    await this._notifyAfterAction('submit');
  }

  /**
   * Cancels the document, after `linkedDocs` when there are some: the
   * controller's whitelisted `cancel_with_linked_docs` cancels them first.
   */
  async cancel(linkedDocs: LinkedDoc[] = []) {
    if (!this.schema.isSubmittable || !this.submitted || this.cancelled) {
      return;
    }

    const document = this.getMethodDocument();
    const cancelled = linkedDocs.length
      ? await api.runDocMethod('cancel_with_linked_docs', document, {
          linked_docs: linkedDocs,
        })
      : await api.runDocMethod('cancel', document);
    await this._setSaved(cancelled, 'cancel');
    await this._notifyAfterAction('cancel');
  }

  async delete() {
    if (this.notInserted) {
      forgetFrappeDoc(this);
    }

    if (!this.canDelete) {
      return;
    }

    await this.trigger('beforeDelete');
    await api.deleteDocument(this.doctype, this.name!);
    forgetFrappeDoc(this);
    await this._notifyAfterAction('delete');
  }

  async trigger(event: string, params?: unknown) {
    if (this[event]) {
      await (this[event] as (args: unknown) => Promise<void>)(params);
    }

    await super.trigger(event, params);
  }

  getSum(tablefield: string, childfield: string, convertToFloat = true) {
    const childDocs = (this.get(tablefield) as FrappeDoc[]) ?? [];
    const sum = childDocs
      .map((d) => {
        const value = d.get(childfield) ?? 0;
        if (!isPesa(value)) {
          try {
            return this.fyo.pesa(value as string | number);
          } catch (err) {
            (err as Error).message += ` value: '${String(
              value
            )}' of type: ${typeof value}, fieldname: '${tablefield}', childfield: '${childfield}'`;
            throw err;
          }
        }

        return value;
      })
      .reduce((a, b) => a.add(b), this.fyo.pesa(0));

    if (convertToFloat) {
      return sum.float;
    }

    return sum;
  }

  async setAndSync(
    fieldname: string | DocValueMap,
    value?: DocValue | FrappeDoc[]
  ) {
    await this.set(fieldname, value);
    return await this.sync();
  }

  /** A new copy with unsaved edits, as Desk's Duplicate copies a document. */
  duplicate(): Promise<FrappeDoc> {
    const values = this.getDocValueCopy();
    if (this.schema.naming === 'manual') {
      values.name = `${this.name!} CPY`;
    }

    const copy = newFrappeDoc(this.schemaName, values);
    // The copy takes new values for the fields it leaves out, such as today's
    // date, so the server fills what follows them, such as that date's exchange rate.
    for (const field of this.schema.fields) {
      if (this.isNoCopy(field.fieldname) && !field.readOnly) {
        copy._changedSincePreview.add(field.fieldname);
      }
    }
    // A save previews first, even if this preview fails.
    copy.schedulePreview();

    return Promise.resolve(copy);
  }

  /** Whether the DocType marks the field no_copy. */
  isNoCopy(fieldname: string): boolean {
    return getDocType(this.schemaName).meta.fields.some(
      (field) => field.fieldname === fieldname && field.no_copy
    );
  }

  /** Values for a copy: none of the fields the DocTypes mark no_copy, in rows too. */
  getDocValueCopy(): DocValueMap {
    const values: DocValueMap = {};
    for (const field of this.schema.fields) {
      if (
        field.meta ||
        field.fieldname === 'name' ||
        this.isNoCopy(field.fieldname)
      ) {
        continue;
      }

      const value = this[field.fieldname];
      values[field.fieldname] = Array.isArray(value)
        ? (value as FrappeDoc[]).map((row) => row.getDocValueCopy())
        : (value as DocValue);
    }

    return values;
  }

  // Lifecycle hooks, which `trigger` calls by name and models override.
  // A hook that runs before an action must not save the document.

  async change({ changed }: ChangeArg) {
    if (changed) {
      this._changedSincePreview.add(changed);
      this._serverFilled.delete(changed);
    }

    // An unsaved document shows the name Frappe will give it.
    if (changed && changed === this.namingField && this.notInserted) {
      this.name = this[changed] as string;
    }

    if (changed === 'name' || (changed && changed === this.namingField)) {
      this._temporaryName = false;
    }

    this.schedulePreview();
  }

  /** A save waits for a running preview, then takes the fills of the last edit and of missing values. */
  async beforeSync() {
    await this._previewing;
    if (this.previewMethod && (this._isPreviewDue || this.hasMissingValues)) {
      await this.preview();
    }
  }

  async afterSync() {}
  async beforeDelete() {}
  async afterDelete() {}

  /** Mandatory values are missing, which a preview may fill. */
  get hasMissingValues(): boolean {
    return this._getDocAndRows().some((doc) => doc.missingFields.length > 0);
  }

  /** Previews once edits pause, as the scheduler times it; see `setPreviewScheduler`. */
  schedulePreview() {
    this._unschedulePreview();
    if (!this.previewMethod || !this.canEdit || !this.dirty) {
      return;
    }

    this._isPreviewDue = true;
    this._cancelScheduledPreview = previewScheduler(() => this.startPreview());
  }

  _unschedulePreview() {
    this._cancelScheduledPreview?.();
    this._cancelScheduledPreview = undefined;
  }

  /**
   * Runs `change` with no preview meanwhile; previews asked for wait, then
   * send the values it leaves. It must not wait for a preview itself.
   */
  async holdPreviews<T>(change: () => Promise<T>): Promise<T> {
    const outer = this._heldPreviews;
    let release!: () => void;
    this._heldPreviews = new Promise((resolve) => (release = resolve));
    try {
      return await change();
    } finally {
      this._heldPreviews = outer;
      release();
    }
  }

  /** Previews now, for no caller to wait on, e.g. as a form opens; shows a failure as a toast. */
  startPreview() {
    this.preview().catch(showPreviewError);
  }

  /** Resolves once the server filled the last edit: waits for a running preview and runs a scheduled one now. */
  async whenFilled() {
    await this._previewing;
    if (this._cancelScheduledPreview) {
      await this.preview();
    }
  }

  /**
   * Leaves fields to the server until the user edits one: previews send them
   * empty, so the server fills them. A document without a preview clears
   * them, so its save sends them empty.
   */
  leaveToServer(fieldnames: string[]) {
    for (const fieldname of fieldnames) {
      this._serverFilled.add(fieldname);
      if (!this.isPreviewed) {
        this[fieldname] = null;
      }
    }
  }

  /** Whether the server previews the document, or the document its row is in. */
  get isPreviewed(): boolean {
    return !!(this.previewMethod ?? this.parentdoc?.previewMethod);
  }

  /** Shows what the server would fill for the unsaved values; dropped if they changed meanwhile. */
  async preview(kwargs?: Record<string, unknown>) {
    while (this._heldPreviews) {
      await this._heldPreviews;
    }

    this._unschedulePreview();
    if (!this.previewMethod || !this.canEdit) {
      return;
    }

    const previewing = this._previewAndApply(kwargs);
    this._previewing = previewing.catch(() => undefined);
    await previewing;
  }

  async _previewAndApply(kwargs?: Record<string, unknown>) {
    const edits = this._edits;
    const document = this.getMethodDocument({
      keepRowNames: true,
      clearServerFilled: true,
    });
    const previewed = await this._fetchPreview(document, {
      changed: this.getChanged(),
      ...kwargs,
    });
    if (edits !== this._edits || !this.dirty) {
      return;
    }

    this._isPreviewDue = false;
    this._getDocAndRows().forEach((doc) => doc._changedSincePreview.clear());
    if (previewed) {
      this.applyPreview(this.toDocValues(previewed));
    }
  }

  /** The fields edited since the last preview: the document's own, and a row's as `table.row.field`. */
  getChanged(): string[] {
    const rowFields = this._getDocAndRows()
      .slice(1)
      .flatMap((row) =>
        [...row._changedSincePreview].map(
          (fieldname) => `${row.parentFieldname!}.${row.name!}.${fieldname}`
        )
      );
    return [...this._changedSincePreview, ...rowFields];
  }

  /** The server's preview, or none for a document changed elsewhere, which only its save reports. */
  async _fetchPreview(
    document: DocValues,
    kwargs?: Record<string, unknown>
  ): Promise<DocValues | undefined> {
    try {
      return await api.runDocMethod(this.previewMethod!, document, kwargs);
    } catch (error) {
      if (error instanceof ConflictError) {
        return;
      }

      throw error;
    }
  }

  /**
   * Takes the values the server returned, and remembers the ones it filled
   * as the server's. A value the user entered and the server only corrected,
   * like a return's sign, stays the user's.
   */
  applyPreview(previewed: DocValueMap) {
    for (const field of this.schema.fields) {
      const { fieldname } = field;
      if (field.meta || fieldname === 'name') {
        continue;
      }

      if (field.fieldtype === 'Table') {
        const rows = previewed[fieldname] as DocValueMap[] | undefined;
        if (rows) {
          this._applyPreviewRows(fieldname, rows);
        }

        continue;
      }

      // Frappe leaves empty values out of the documents it sends.
      const value = previewed[fieldname] ?? toDocValue(null, field, this.fyo);
      if (!areDocValuesEqual(value as DocValue, this[fieldname] as DocValue)) {
        this._rememberFilled(fieldname);
        this[fieldname] = value;
      }
    }
  }

  /** A value the server filled: one it was sent empty. */
  _rememberFilled(fieldname: string) {
    const sent = this[fieldname] as DocValue;
    if (this._serverFilled.has(fieldname) || !isDocValueTruthy(sent)) {
      this._serverFilled.add(fieldname);
    }
  }

  /** Rows as the server returned them: sent rows by name, and any rows it added. */
  _applyPreviewRows(fieldname: string, previewedRows: DocValueMap[]) {
    const rows = (this[fieldname] ?? []) as FrappeDoc[];
    const nextRows = previewedRows.map((values) => {
      const row = rows.find(({ name }) => name === values.name);
      if (!row) {
        return this._getChildDoc({ ...values, name: undefined }, fieldname);
      }

      row.applyPreview(values);
      return row;
    });
    setChildDocIdx(nextRows);
    this[fieldname] = nextRows;
  }
}

export interface FrappeValueOptions {
  /** Sends every row's name, for a method that matches its answer to the rows sent. */
  keepRowNames?: boolean;
  /** Leaves out the values a preview filled, so the server fills them again. */
  clearServerFilled?: boolean;
}

async function showPreviewError(error: unknown) {
  const { showToast } = await import('src/utils/interactive');
  const message = error instanceof Error ? error.message : String(error);
  showToast({ type: 'error', message });
}
