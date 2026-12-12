import { translateSchema, TranslationString } from 'fyo/utils/translation';
import { isHsnCodeHidden } from 'models/regionalModels/in/hsnCode';
import type { Field, Schema } from 'schemas/types';
import { fyo } from 'src/initFyo';
import { schemaTranslateables } from 'utils/translationHelpers';
import { FrappeDoc } from './document';
import {
  getDocType,
  getFrappeModels,
  isFrappeBacked,
  setDocType,
  type FrappeDocType,
  type FrappeModel,
} from './doctypes';
import { isTableDocField } from './fieldProperties';
import { getOpenFrappeDocs } from './documents';
import { getBooksMeta, type BooksMeta, type DocTypeMeta } from './meta';
import {
  getNamingField,
  getTableSchemaName,
  toSchema,
  withoutBooksPrefix,
  type Placements,
  type Presentation,
} from './schema';

const QUICK_VIEW_SKIPPED_FIELDTYPES = ['Table', 'AttachImage', 'Attachment'];

/** Loads the meta of every model's schema in one request. Screens read it synchronously after this. */
export async function loadFrappeDocTypes() {
  const models = getFrappeModels();
  const booksMeta = await getModelsMeta(models);
  setDocTypes(models, booksMeta);

  fyo.observer.on('sync:CustomForm', reloadCustomized);
  fyo.observer.on('delete:CustomForm', reloadCustomized);
}

/** A schema by name, as its DocType's meta and model's presentation make it. */
export function getSchema(schemaName: string): Schema | undefined {
  return isFrappeBacked(schemaName) ? getDocType(schemaName).schema : undefined;
}

export function getField(
  schemaName: string,
  fieldname: string
): Field | undefined {
  return getSchema(schemaName)?.fields.find(
    (field) => field.fieldname === fieldname
  );
}

/** The fields of a schema by name, leaving out names it does not have. */
export function getFields(schemaName: string, fieldnames: string[]): Field[] {
  return fieldnames
    .map((fieldname) => getField(schemaName, fieldname))
    .filter((field): field is Field => !!field);
}

/**
 * The fields of export and import files: the schema's `fileFields` in their
 * order, then its custom and meta fields; else all its stored fields. Fields
 * the user cannot read are left out, as the server sends no values for them.
 */
export function getFileFields(schemaName: string): Field[] {
  const schema = getSchema(schemaName)!;
  // Insert-only and client values are not the DocType's, so files cannot hold them.
  const fields = schema.fields.filter(
    (field) => !field.insertOnly && !field.clientOnly && !field.unreadable
  );
  const { fileFields } = schema;
  if (!fileFields) {
    return fields;
  }

  const listed = getFields(schemaName, fileFields).filter(
    (field) => !field.unreadable
  );
  const rest = fields.filter(
    (field) => (field.isCustom || field.meta) && !listed.includes(field)
  );
  return [...listed, ...rest];
}

/** HSN/SAC is India's GST code, so other companies' files leave it out by default, as their forms do. */
export function isHiddenRegionalField(field: Field): boolean {
  return field.fieldname === 'gst_hsn_code' && isHsnCodeHidden(fyo);
}

/**
 * The fields a quick view of a document lists, in file order. The quick view
 * heads with the name, so the naming field is left out.
 */
export function getQuickViewFields(schemaName: string): Field[] {
  const names = ['name', getNamingField(getDocType(schemaName).meta)];
  return getFileFields(schemaName).filter(
    (field) =>
      !QUICK_VIEW_SKIPPED_FIELDTYPES.includes(field.fieldtype) &&
      !names.includes(field.fieldname) &&
      !isHiddenRegionalField(field) &&
      !field.hidden &&
      !field.meta
  );
}

/** The fields list and global search match besides the name. */
export function getSearchFields(schemaName: string): string[] {
  const { search_fields = '' } = getDocType(schemaName).meta;
  return search_fields
    .split(',')
    .map((fieldname) => fieldname.trim())
    .filter(Boolean);
}

/** The schema name of every model, in `frappeModels` order. */
export function getAllSchemaNames(): string[] {
  return getFrappeModels().map(([name]) => name);
}

/** The DocType of each model's schema, by schema name, in schema name order. */
export function getSchemaDoctypes(): Record<string, string> {
  const doctypes = getFrappeModels().map(
    ([name, Model]) => [name, Model.doctype] as const
  );
  return Object.fromEntries(doctypes.sort(([a], [b]) => (a < b ? -1 : 1)));
}

/** The single schemas, e.g. to load the settings at startup. */
export function getSingleSchemaNames(): string[] {
  return getAllSchemaNames().filter((name) => getSchema(name)?.isSingle);
}

/** The schema that shows `name`: a schema name, or a DocType that a Frappe-backed document holds. */
export function toSchemaName(name: string): string | undefined {
  if (getSchema(name)) {
    return name;
  }

  const schemaName = getSchemaNames()[name] ?? getTableSchemaName(name);
  return getSchema(schemaName) ? schemaName : undefined;
}

/** The label /books shows for a doctype: its schema's, e.g. `Sales Invoice` for `Books Sales Invoice`. */
export function getDoctypeLabel(doctype: string): string {
  const schemaName = toSchemaName(doctype);
  return (schemaName && getSchema(schemaName)?.label) || doctype;
}

/** The model whose statics (actions, list settings, link filters) present a schema. */
export function getModel(schemaName: string): typeof FrappeDoc | undefined {
  return isFrappeBacked(schemaName) ? getDocType(schemaName).Model : undefined;
}

/** The meta of the models' doctypes. */
async function getModelsMeta(models: [string, FrappeModel][]) {
  return await getBooksMeta(models.map(([, Model]) => Model.doctype));
}

/** Stores each model's doctype and tables, as their meta and the custom field placements make them. */
function setDocTypes(models: [string, FrappeModel][], booksMeta: BooksMeta) {
  for (const [schemaName, Model] of models) {
    setDocType(schemaName, buildDocType(schemaName, Model, booksMeta));
  }
}

function buildDocType(
  schemaName: string,
  Model: FrappeModel,
  booksMeta: BooksMeta
): FrappeDocType {
  const byName = new Map(booksMeta.metas.map((meta) => [meta.name, meta]));
  const meta = byName.get(Model.doctype)!;
  const docType = toDocType(
    meta,
    schemaName,
    Model,
    booksMeta.placements[meta.name]
  );
  docType.tables = getTables(meta, byName, Model, booksMeta);
  setCompanyRowAccess(docType);
  return docType;
}

/** A field kept in a company row is as hidden and read only as the row field it shows. */
function setCompanyRowAccess({ schema, tables }: FrappeDocType) {
  for (const field of schema.fields) {
    const rowField =
      field.companyTable &&
      tables[field.companyTable]?.schema.fields.find(
        ({ fieldname }) => fieldname === field.fieldname
      );
    if (rowField) {
      field.hidden ||= rowField.hidden;
      field.readOnly ||= rowField.readOnly;
    }
  }
}

function getTables(
  meta: DocTypeMeta,
  byName: Map<string, DocTypeMeta>,
  Model: FrappeModel,
  booksMeta: BooksMeta
) {
  const tables: FrappeDocType['tables'] = {};
  for (const field of meta.fields) {
    const child = isTableDocField(field)
      ? byName.get(field.options!)
      : undefined;
    if (child) {
      const name = getTableSchemaName(child.name);
      const RowModel = Model.rowModels[field.fieldname] ?? FrappeDoc;
      // Rows take their parent's permissions, as in Frappe.
      tables[field.fieldname] = toDocType(
        { ...child, permissions: meta.permissions },
        name,
        RowModel,
        booksMeta.placements[child.name],
        field.permlevel
      );
    }
  }

  return tables;
}

function toDocType(
  meta: DocTypeMeta,
  schemaName: string,
  Model: FrappeModel,
  placements: Placements = {},
  tableLevel?: number
): FrappeDocType {
  // Rows without a model of their own are labelled by their doctype.
  const presentation: Presentation = {
    ...Model.presentation,
    label: Model.presentation.label || withoutBooksPrefix(meta.name),
  };
  const schema = toSchema(meta, schemaName, presentation, {
    schemaNames: getSchemaNames(),
    roles: window.frappe.boot?.user?.roles ?? [],
    placements,
    tableLevel,
  });
  const languageMap = TranslationString.prototype.languageMap;
  if (languageMap) {
    translateSchema(
      schema as unknown as Record<string, unknown>,
      languageMap,
      schemaTranslateables
    );
  }

  return { doctype: meta.name, meta, schema, Model, tables: {}, placements };
}

/** Schema names by doctype: each model's. */
function getSchemaNames(): Record<string, string | undefined> {
  return Object.fromEntries(
    Object.entries(getSchemaDoctypes()).map(([name, doctype]) => [
      doctype,
      name,
    ])
  );
}

/** Shows a customized form's new fields: reloads the doctypes that show or hold the customized doctype. */
async function reloadCustomized(customized: unknown) {
  for (const [schemaName, Model] of getFrappeModels()) {
    const shown = getShownDocTypes(schemaName);
    if (shown.some(({ doctype }) => doctype === customized)) {
      // A customized table refreshes the rows of the open documents that hold it.
      await reloadModel(schemaName, Model, [
        toSchemaName(customized as string)!,
      ]);
    }
  }
}

/** Reloads a model's doctype and refreshes the open documents' schemas of `refreshed` names. */
async function reloadModel(
  schemaName: string,
  Model: FrappeModel,
  refreshed: string[]
) {
  setDocTypes(
    [[schemaName, Model]],
    await getModelsMeta([[schemaName, Model]])
  );
  for (const doc of getOpenFrappeDocs(schemaName)) {
    for (const name of refreshed) {
      doc.refreshSchema(name);
    }
  }
}

/** A model's doctype and its tables'. */
function getShownDocTypes(schemaName: string): FrappeDocType[] {
  const docType = getDocType(schemaName);
  return [docType, ...Object.values(docType.tables).map((table) => table!)];
}
