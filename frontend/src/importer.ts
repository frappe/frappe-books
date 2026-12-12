import { Fyo } from 'fyo';
import { DocValue } from 'fyo/core/types';
import { getEmptyValuesByFieldTypes, isPesa } from 'fyo/utils';
import { ValidationError } from 'fyo/utils/errors';
import { hasDocTypePermission } from 'fyo/utils/permissions';
import { ModelNameEnum } from 'models/types';
import {
  Field,
  FieldType,
  FieldTypeEnum,
  OptionField,
  RawValue,
  Schema,
  TargetField,
} from 'schemas/types';
import { getDocType } from 'src/frappe/doctypes';
import {
  getFileFields,
  getSchema,
  isHiddenRegionalField,
} from 'src/frappe/registry';
import { getNamingField } from 'src/frappe/schema';
import { toDocValue, toFrappeValue } from 'src/frappe/values';
import { getCsvKey } from 'src/utils/export';
import { isSwitchedOn } from 'src/utils/featureSwitches';
import { generateCSV, parseCSV } from 'utils/csvParser';
import { getValueMapFromList } from 'utils/index';

export type TemplateField = Field & TemplateFieldProps;

/** The schemas the Import Wizard offers that the user may import. */
export function getImportableSchemaNames(fyo: Fyo): ModelNameEnum[] {
  // Frappe's Data Import imports, so the user must be able to make one.
  if (!hasDocTypePermission(fyo.store.permissions, 'Data Import', 'create')) {
    return [];
  }

  return IMPORTABLES.filter(
    (schemaName) => isSwitchedOn(schemaName) && fyo.can(schemaName, 'import')
  );
}

const IMPORTABLES = [
  ModelNameEnum.SalesInvoice,
  ModelNameEnum.PurchaseInvoice,
  ModelNameEnum.PaymentEntry,
  ModelNameEnum.Customer,
  ModelNameEnum.Supplier,
  ModelNameEnum.Item,
  ModelNameEnum.JournalEntry,
  ModelNameEnum.ItemTaxTemplate,
  ModelNameEnum.Account,
  ModelNameEnum.Address,
  ModelNameEnum.NumberSeries,
  ModelNameEnum.StockEntry,
  ModelNameEnum.DeliveryNote,
  ModelNameEnum.PurchaseReceipt,
  ModelNameEnum.Warehouse,
];

/** A CSV that Frappe's Data Import reads, and the grid row of each of its data rows. */
export interface ImportFile {
  csv: string;
  gridRows: number[];
}

/** The grid rows behind file rows Frappe names, counting the header as row 1. */
export function getGridRows(file: ImportFile, fileRows: number[]): number[] {
  return fileRows.map((row) => file.gridRows[row - 2]);
}

type TemplateFieldProps = {
  schemaName: string;
  schemaLabel: string;
  fieldKey: string;
  parentSchemaChildField?: TargetField;
};

/** A grid cell: the file's text, its value under the column's field, and the user's edit as text. */
type ValueMatrixItem =
  | {
      value: DocValue;
      rawValue?: RawValue;
      editedText?: string;
      error?: boolean;
    }
  | {
      value?: DocValue;
      rawValue: RawValue;
      editedText?: string;
      error?: boolean;
    };

type ValueMatrix = ValueMatrixItem[][];

type ImportColumn = { index: number; field: TemplateField; key: string };

const skippedFieldsTypes: FieldType[] = [
  FieldTypeEnum.AttachImage,
  FieldTypeEnum.Attachment,
  FieldTypeEnum.Table,
];

/**
 * Grid of the Import Wizard
 * - Takes in unstructured CSV data and maps its columns to template fields
 * - Writes the grid as a file for Frappe's Data Import, which saves the documents
 */
export class Importer {
  schemaName: string;
  fyo: Fyo;

  /**
   * The template field of each grid column, or null for a column without
   * one. Its length is the grid's width, which every row has.
   */
  assignedTemplateFields: (string | null)[];

  /** Whether the grid's columns came from a file. */
  hasFile = false;

  /**
   * Map of all the template fields that can be imported.
   */
  templateFieldsMap: Map<string, TemplateField>;

  /** Fields the user picked or left out; a file's header no longer picks them. */
  pickedByUser = new Set<string>();

  /**
   * Maps user-facing CSV headers to their template field keys.
   */
  templateFieldKeysByHeader: Map<string, string>;

  /** The same, by lowercased header, for a header whose case differs; an ambiguous one is left out. */
  templateFieldKeysByFoldedLabel: Map<string, string>;

  /**
   * Maps template field keys to the headers used in generated CSV files.
   */
  templateHeadersByFieldKey: Map<string, string>;

  /**
   * Map of Fields that have been picked, i.e.
   * - Fields which will be included in the template
   * - Fields for which values will be provided
   */
  templateFieldsPicked: Map<string, boolean>;

  /**
   * Matrix containing the raw values which will be converted to
   * doc values before importing.
   */
  valueMatrix: ValueMatrix;

  /**
   * Used if an options field is imported where the import data
   * provided maybe the label and not the value
   */
  optionsMap: {
    values: Record<string, Set<string>>;
    labelValueMap: Record<string, Record<string, string>>;
  };

  constructor(schemaName: string, fyo: Fyo) {
    if (!getSchema(schemaName)) {
      throw new ValidationError(
        `Invalid schemaName ${schemaName} found in importer`
      );
    }

    this.schemaName = schemaName;
    this.fyo = fyo;
    this.valueMatrix = [];
    this.optionsMap = {
      values: {},
      labelValueMap: {},
    };

    const templateFields = getTemplateFields(schemaName);
    this.templateFieldsMap = new Map();
    this.templateFieldsPicked = new Map();

    // Another country's fields can still be picked, for a file that holds them.
    templateFields.forEach((f) => {
      this.templateFieldsMap.set(f.fieldKey, f);
      this.templateFieldsPicked.set(f.fieldKey, !isHiddenRegionalField(f));
    });
    this.assignedTemplateFields = this.getPickedFieldKeys();

    const { fieldKeysByHeader, fieldKeysByFoldedLabel, headersByFieldKey } =
      getTemplateHeaderMaps(templateFields);
    this.templateFieldKeysByHeader = fieldKeysByHeader;
    this.templateFieldKeysByFoldedLabel = fieldKeysByFoldedLabel;
    this.templateHeadersByFieldKey = headersByFieldKey;
  }

  selectFile(data: string) {
    this.selectParsed(parseCSV(data));
  }

  /** Labels of the template fields assigned to more than one column. */
  getDuplicateColumns(): string[] {
    const assigned = new Set<string>();
    const duplicates = new Set<string>();
    for (const key of this.assignedTemplateFields) {
      const tf = this.templateFieldsMap.get(key ?? '');
      if (!key || !tf) {
        continue;
      }

      if (assigned.has(key)) {
        duplicates.add(getColumnLabel(tf));
      }

      assigned.add(key);
    }

    return [...duplicates];
  }

  /** Labels of the required template fields no column is assigned to. */
  getMissingRequiredColumns(): string[] {
    const assigned = new Set(this.assignedTemplateFields);
    return [...this.templateFieldsMap.values()]
      .filter((tf) => tf.required && !assigned.has(tf.fieldKey))
      .map(getColumnLabel);
  }

  /**
   * Includes or leaves out a template field. Until there are rows, the
   * columns are the picked fields. Then leaving a field out frees its
   * columns, and picking one adds an empty column unless a file gave them.
   */
  pickColumn(fieldKey: string, picked: boolean) {
    this.pickedByUser.add(fieldKey);
    this.templateFieldsPicked.set(fieldKey, picked);
    if (!this.valueMatrix.length) {
      this.assignedTemplateFields = this.getPickedFieldKeys();
      return;
    }

    if (!picked) {
      this.unassign(fieldKey);
    } else if (
      !this.hasFile &&
      !this.assignedTemplateFields.includes(fieldKey)
    ) {
      this.setTemplateField(this.assignedTemplateFields.length, fieldKey);
    }
  }

  get numColumnsPicked(): number {
    return this.getPickedFieldKeys().length;
  }

  getPickedFieldKeys(): string[] {
    return [...this.templateFieldsPicked]
      .filter(([, picked]) => picked)
      .map(([key]) => key);
  }

  /** Frees each column assigned to a field. */
  unassign(fieldKey: string) {
    this.assignedTemplateFields.forEach((key, index) => {
      if (key === fieldKey) {
        this.setTemplateField(index, null);
      }
    });
  }

  /** Keeps only the rows at `indexes`, to import them again. */
  keepRows(indexes: number[]) {
    this.valueMatrix = this.valueMatrix.filter((_, index) =>
      indexes.includes(index)
    );
  }

  checkCellErrors() {
    const assigned = this.assignedTemplateFields
      .map((key, index) => ({
        key,
        index,
        tf: this.templateFieldsMap.get(key ?? ''),
      }))
      .filter(({ key, tf }) => !!key && !!tf) as {
      key: string;
      index: number;
      tf: TemplateField;
    }[];

    // A row without a name belongs to no document, so the import would leave it out.
    const nameIndex = this.getNameIndex();
    const cellErrors = [];
    for (let i = 0; i < this.valueMatrix.length; i++) {
      const row = this.valueMatrix[i];
      for (const { tf, index } of assigned) {
        const isUnnamed = index === nameIndex && !row[index]?.value;
        if (!row[index]?.error && !isUnnamed) {
          continue;
        }

        const rowLabel = this.fyo.t`Row ${i + 1}`;
        const columnLabel = getColumnLabel(tf);
        cellErrors.push(`(${rowLabel}, ${columnLabel})`);
      }
    }

    return cellErrors;
  }

  /**
   * The grid as Frappe's Data Import reads it: the rows of a document follow
   * each other, and only the first holds the document's own values.
   */
  getImportFile(): ImportFile {
    const columns = this.getImportColumns();
    const rows = [['docstatus', ...columns.map(({ key }) => key)]];
    const gridRows: number[] = [];
    for (const indexes of this.getDocumentRows()) {
      const parentTexts = columns.map((column) =>
        this.getParentText(indexes, column)
      );
      for (const [position, index] of indexes.entries()) {
        rows.push(
          this.getImportRow(index, columns, position ? null : parentTexts)
        );
        gridRows.push(index);
      }
    }

    return { csv: generateCSV(rows), gridRows };
  }

  /**
   * One grid row as a file row. A document's first row gets `parentTexts` and
   * its docstatus, so Frappe starts a new document there even if the other
   * parent cells are empty; later rows leave the parent cells empty.
   */
  getImportRow(
    index: number,
    columns: ImportColumn[],
    parentTexts: string[] | null
  ): string[] {
    const cells = columns.map((column, i) =>
      column.field.parentSchemaChildField
        ? this.getCellText(this.valueMatrix[index], column)
        : (parentTexts?.[i] ?? '')
    );
    return [parentTexts ? '0' : '', ...cells];
  }

  /** The assigned columns Frappe imports, with the column key it reads each from. */
  getImportColumns(): ImportColumn[] {
    const schema = getSchema(this.schemaName)!;
    return this.assignedTemplateFields.flatMap((fieldKey, index) => {
      const field = this.templateFieldsMap.get(fieldKey ?? '');
      const key = field && getImportColumnKey(field, schema);
      return key ? [{ index, field, key }] : [];
    });
  }

  /**
   * Grid rows by document, as the name column groups them. Rows without a
   * name are left out. A DocType its template gives no name column, like an
   * address its script names, takes a document per row.
   */
  getDocumentRows(): number[][] {
    const nameIndex = this.getNameIndex();
    if (nameIndex === -1) {
      return this.valueMatrix.map((_, index) => [index]);
    }

    const documents = new Map<string, number[]>();
    for (const [index, row] of this.valueMatrix.entries()) {
      const name = row[nameIndex]?.value;
      if (typeof name === 'string') {
        documents.set(name, [...(documents.get(name) ?? []), index]);
      }
    }

    return [...documents.values()];
  }

  /** The name a grid row gives its document, else the row's number, e.g. for an Address. */
  getRowName(index: number): string {
    const name = this.valueMatrix[index]?.[this.getNameIndex()]?.value;
    return name ? String(name) : this.fyo.t`Row ${index + 1}`;
  }

  /** The column of the field that names a document: its naming field, or its name. */
  getNameIndex(): number {
    const { meta } = getDocType(this.schemaName);
    const fieldname = getNamingField(meta) ?? 'name';
    return this.assignedTemplateFields.indexOf(
      `${this.schemaName}.${fieldname}`
    );
  }

  /** A document's value in a parent column: its last row with one wins. */
  getParentText(indexes: number[], column: ImportColumn): string {
    const texts = indexes.map((index) =>
      this.getCellText(this.valueMatrix[index], column)
    );
    return texts.findLast(Boolean) ?? '';
  }

  /** A cell as text Frappe's Data Import parses. */
  getCellText(
    row: ValueMatrix[number],
    { index, field }: ImportColumn
  ): string {
    return this.getText(row[index]?.value, field);
  }

  /** A value as text Frappe's Data Import parses, and the grid reads again. */
  getText(value: DocValue | undefined, field: Field): string {
    if (value === null || value === undefined) {
      return '';
    }

    if (isPesa(value)) {
      return String(value.float);
    }

    return String(toFrappeValue(value, field, this.fyo) ?? '');
  }

  selectParsed(parsed: string[][]): void {
    // An unreadable file leaves the last one in place.
    if (!parsed?.length) {
      throw new ValidationError(
        this.fyo
          .t`The file has no rows that can be read. Check that it is a valid CSV file.`
      );
    }

    // A new file replaces the rows; the user's column picks stay.
    this.hasFile = true;
    this.valueMatrix = [];
    this.unpickRegionalColumns();
    const headerIndex = this.getHeaderIndex(parsed);
    this.assignedTemplateFields =
      headerIndex === -1
        ? parsed[0].map(() => null)
        : parsed[headerIndex].map(
            (value) =>
              this.getPickedFieldKey(value) ?? this.pickRegionalColumn(value)
          );

    this.assignValueMatrixFromParsed(parsed.slice(headerIndex + 1));
  }

  /**
   * The first header row in the first four, or -1. A Books export has a row
   * of keys under its labels, which wins; a data row that names a field does not.
   */
  getHeaderIndex(parsed: string[][]): number {
    const index = parsed.slice(0, 4).findIndex((row) => this.isHeaderRow(row));
    const next = parsed[index + 1];
    if (index !== -1 && next && this.isKeyRow(next)) {
      return index + 1;
    }

    return index;
  }

  assignValueMatrixFromParsed(parsed: string[][]) {
    if (!parsed?.length) {
      return;
    }

    for (const row of parsed) {
      this.pushToValueMatrixFromParsedRow(row);
    }
    this.padRows();
  }

  /** Gives each row an empty cell in each column it is short of, as a short file row leaves them. */
  padRows() {
    const width = this.assignedTemplateFields.length;
    for (const row of this.valueMatrix) {
      for (let index = row.length; index < width; index++) {
        row.push(this.getValueMatrixItem(index, ''));
      }
    }
  }

  pushToValueMatrixFromParsedRow(row: string[]) {
    const vmRow: ValueMatrix[number] = [];
    for (let i = 0; i < row.length; i++) {
      const rawValue = row[i];
      const index = Number(i);

      if (index >= this.assignedTemplateFields.length) {
        this.assignedTemplateFields.push(null);
      }

      vmRow.push(this.getValueMatrixItem(index, rawValue));
    }

    this.valueMatrix.push(vmRow);
  }

  setTemplateField(index: number, key: string | null) {
    if (index >= this.assignedTemplateFields.length) {
      this.assignedTemplateFields.push(key);
    } else {
      this.assignedTemplateFields[index] = key;
    }

    this.padRows();
    this.updateValueMatrixColumn(index);
  }

  updateValueMatrixColumn(index: number) {
    for (const row of this.valueMatrix) {
      row[index] = this.convertCell(index, row[index]);
    }
  }

  /** A cell read again under its column's field: the user's edit if any, else the file's text. */
  convertCell(
    index: number,
    { rawValue = null, editedText }: ValueMatrixItem
  ): ValueMatrixItem {
    if (editedText === undefined) {
      return this.getValueMatrixItem(index, rawValue);
    }

    return {
      ...this.getValueMatrixItem(index, editedText),
      rawValue,
      editedText,
    };
  }

  /** Sets a cell the user edited, keeping the edit as text under the column's field. */
  setCell(rowIndex: number, index: number, value: DocValue) {
    const field = this.getField(index);
    const row = this.valueMatrix[rowIndex];
    row[index] = {
      value,
      rawValue: row[index]?.rawValue,
      editedText: field ? this.getText(value, field) : String(value ?? ''),
    };
  }

  /** The template field assigned to a column, if any. */
  getField(index: number): TemplateField | undefined {
    return this.templateFieldsMap.get(this.assignedTemplateFields[index] ?? '');
  }

  getValueMatrixItem(index: number, rawValue: RawValue) {
    const vmi: ValueMatrixItem = { rawValue };
    const key = this.assignedTemplateFields[index];
    if (!key) {
      return vmi;
    }

    const tf = this.templateFieldsMap.get(key);
    if (!tf) {
      return vmi;
    }

    if (vmi.rawValue === '') {
      vmi.value = null;
      return vmi;
    }

    if ('options' in tf && typeof vmi.rawValue === 'string') {
      return this.getOptionFieldVmi(vmi, tf);
    }

    if (tf.fieldtype === FieldTypeEnum.Check) {
      return this.getCheckVmi(vmi);
    }

    try {
      vmi.value = toDocValue(rawValue, tf, this.fyo);
    } catch {
      vmi.error = true;
    }

    return vmi;
  }

  /** A Check as a file or a list shows it: 1/0, Yes/No or True/False; other text is an error. */
  getCheckVmi({ rawValue }: ValueMatrixItem): ValueMatrixItem {
    const text = String(rawValue).trim().toLowerCase();
    const yes = ['1', 'yes', 'true', this.fyo.t`Yes`.toLowerCase()];
    const no = ['0', 'no', 'false', this.fyo.t`No`.toLowerCase()];
    if (yes.includes(text) || no.includes(text)) {
      return { value: yes.includes(text), rawValue };
    }

    return { error: true, value: null, rawValue };
  }

  getOptionFieldVmi(
    { rawValue }: ValueMatrixItem,
    tf: OptionField & TemplateFieldProps
  ): ValueMatrixItem {
    if (typeof rawValue !== 'string') {
      return { error: true, value: null, rawValue };
    }

    if (!tf?.options.length) {
      return { value: null, rawValue };
    }

    if (!this.optionsMap.labelValueMap[tf.fieldKey]) {
      const values = new Set(tf.options.map(({ value }) => value));
      const labelValueMap = getValueMapFromList(tf.options, 'label', 'value');

      this.optionsMap.labelValueMap[tf.fieldKey] = labelValueMap;
      this.optionsMap.values[tf.fieldKey] = values;
    }

    const hasValue = this.optionsMap.values[tf.fieldKey].has(rawValue);
    if (hasValue) {
      return { value: rawValue, rawValue };
    }

    const value = this.optionsMap.labelValueMap[tf.fieldKey][rawValue];
    if (value) {
      return { value, rawValue };
    }

    return { error: true, value: null, rawValue };
  }

  /** A row of field keys, or one whose cells mostly name fields: a file may add columns of its own. */
  isHeaderRow(row: string[]): boolean {
    const values = row.filter(Boolean);
    const headers = values.filter((value) => this.getFieldKey(value));
    return this.isKeyRow(row) || headers.length * 2 > values.length;
  }

  /** A row that names a field by its key, e.g. `Customer.tax_id`, not by its label. */
  isKeyRow(row: string[]): boolean {
    return row.some((value) => {
      const field = this.templateFieldsMap.get(this.getFieldKey(value) ?? '');
      return !!field && value.startsWith(`${field.schemaName}.`);
    });
  }

  /** Leaves out another country's fields that a previous file picked, so each file picks its own. */
  unpickRegionalColumns() {
    for (const [key, field] of this.templateFieldsMap) {
      if (isHiddenRegionalField(field) && !this.pickedByUser.has(key)) {
        this.templateFieldsPicked.set(key, false);
      }
    }
  }

  /** Picks another country's field that a file's header names, as the template leaves it out only by default. */
  pickRegionalColumn(value: string): string | null {
    const key = this.getFieldKey(value);
    const field = key && this.templateFieldsMap.get(key);
    if (!field || !isHiddenRegionalField(field) || this.pickedByUser.has(key)) {
      return null;
    }

    this.templateFieldsPicked.set(key, true);
    return key;
  }

  /** The picked template field that a field key or header names. */
  getPickedFieldKey(value: string): string | null {
    const key = this.getFieldKey(value);
    return key && this.templateFieldsPicked.get(key) ? key : null;
  }

  /** The template field that a field key, a list export's key or a header names. */
  getFieldKey(value: string): string | undefined {
    if (this.templateFieldsMap.has(value)) {
      return value;
    }

    return (
      this.templateFieldKeysByHeader.get(value) ??
      this.templateFieldKeysByFoldedLabel.get(value.toLowerCase())
    );
  }

  addRow() {
    const valueRow: ValueMatrix[number] = this.assignedTemplateFields.map(
      (key) => {
        key ??= '';
        const { fieldtype } = this.templateFieldsMap.get(key) ?? {};
        let value = null;
        if (fieldtype) {
          value = getEmptyValuesByFieldTypes(fieldtype, this.fyo);
        }

        return { value, rawValue: '' };
      }
    );

    this.valueMatrix.push(valueRow);
  }

  removeRow(index: number) {
    this.valueMatrix = this.valueMatrix.filter((_, i) => i !== index);
  }

  getCSVTemplate(): string {
    const headers: string[] = [];

    for (const [fieldKey, picked] of this.templateFieldsPicked.entries()) {
      if (!picked) {
        continue;
      }

      const header = this.templateHeadersByFieldKey.get(fieldKey);
      if (!header) {
        continue;
      }

      headers.push(header);
    }

    return generateCSV([headers]);
  }
}

function getTemplateHeaderMaps(fields: TemplateField[]) {
  const headerCounts = new Map<string, number>();
  for (const field of fields) {
    const header = getColumnLabel(field);
    headerCounts.set(header, (headerCounts.get(header) ?? 0) + 1);
  }

  const fieldKeysByHeader = new Map<string, string>();
  const headersByFieldKey = new Map<string, string>();
  for (const field of fields) {
    const baseHeader = getColumnLabel(field);
    let header = baseHeader;
    if ((headerCounts.get(baseHeader) ?? 0) > 1) {
      header = `${baseHeader} (${field.schemaLabel})`;
    }

    if (fieldKeysByHeader.has(header)) {
      header = `${baseHeader} [${field.fieldKey}]`;
    }

    fieldKeysByHeader.set(header, field.fieldKey);
    headersByFieldKey.set(field.fieldKey, header);
  }

  // Only labels match in any case; a key in another case is a value, not a header.
  const fieldKeysByFoldedLabel = foldCase(fieldKeysByHeader);
  setCsvKeys(fieldKeysByHeader, fields);
  return { fieldKeysByHeader, fieldKeysByFoldedLabel, headersByFieldKey };
}

/** A list export's CSV names its columns by key, e.g. `SalesInvoice.numberSeries`. */
function setCsvKeys(
  fieldKeysByHeader: Map<string, string>,
  fields: TemplateField[]
) {
  for (const field of fields) {
    const key = getCsvKey(field.schemaName, field.fieldname);
    if (!fieldKeysByHeader.has(key)) {
      fieldKeysByHeader.set(key, field.fieldKey);
    }
  }
}

/** Field keys by lowercased header, leaving out a lowercased header that names two fields. */
export function foldCase(
  fieldKeysByHeader: Map<string, string>
): Map<string, string> {
  const folded = new Map<string, string>();
  const ambiguous = new Set<string>();
  for (const [header, fieldKey] of fieldKeysByHeader) {
    const key = header.toLowerCase();
    if (folded.has(key) && folded.get(key) !== fieldKey) {
      ambiguous.add(key);
    }
    folded.set(key, fieldKey);
  }

  ambiguous.forEach((key) => folded.delete(key));
  return folded;
}

function getTemplateFields(schemaName: string): TemplateField[] {
  const fields: TemplateField[] = [];
  const schemas: { schema: Schema; parentSchemaChildField?: TargetField }[] = [
    { schema: getSchema(schemaName)! },
  ];
  while (schemas.length) {
    const { schema, parentSchemaChildField } = schemas.pop()!;
    for (const field of getOrderedFields(schema)) {
      if (shouldSkipField(field, schema)) {
        continue;
      }

      if (field.fieldtype === FieldTypeEnum.Table) {
        schemas.push({
          schema: getSchema(field.target)!,
          parentSchemaChildField: field,
        });
      }

      if (!skippedFieldsTypes.includes(field.fieldtype)) {
        fields.push(getTemplateField(field, schema, parentSchemaChildField));
      }
    }
  }

  // The name groups a document's rows, so it comes first.
  const nameIndex = fields.findIndex(
    (field) => field.fieldKey === `${schemaName}.name`
  );
  return nameIndex > 0
    ? [fields[nameIndex], ...fields.filter((_, i) => i !== nameIndex)]
    : fields;
}

/** A schema's file fields; a table's rows start with their ID, as Books' templates did. */
function getOrderedFields(schema: Schema): Field[] {
  const fields = getFileFields(schema.name);
  if (!schema.isChild) {
    return fields;
  }

  const isId = (field: Field) => field.fieldname === 'name';
  return [...fields.filter(isId), ...fields.filter((field) => !isId(field))];
}

/**
 * An editable copy of the field. Child rows are checked on save, so none is
 * required here; a document's name groups its rows, so it is.
 */
function getTemplateField(
  field: Field,
  schema: Schema,
  parentSchemaChildField?: TargetField
): TemplateField {
  return {
    ...field,
    readOnly: false,
    required:
      !schema.isChild && (isFilledByUser(field) || field.fieldname === 'name'),
    schemaName: schema.name,
    schemaLabel: schema.label,
    fieldKey: `${schema.name}.${field.fieldname}`,
    parentSchemaChildField,
  };
}

export function getColumnLabel(field: TemplateField): string {
  if (field.parentSchemaChildField) {
    return `${field.label} (${field.parentSchemaChildField.label})`;
  }

  return field.label;
}

function shouldSkipField(field: Field, schema: Schema): boolean {
  // The name of a numbered document only groups its rows; a row's ID is offered as before.
  const isNamedElsewhere = schema.naming === 'numberSeries' || schema.isChild;
  if (isNamedElsewhere && field.fieldname === 'name') {
    return false;
  }

  if (field.computed || field.meta) {
    return true;
  }

  if (field.hidden && !isCompanyTable(field, schema)) {
    return true;
  }

  if (field.readOnly && !isFilledByUser(field)) {
    return true;
  }

  return false;
}

/** A table the form hides behind a field that edits the current company's row, e.g. a party's accounts. */
function isCompanyTable(field: Field, schema: Schema): boolean {
  return schema.fields.some(
    ({ companyTable }) => companyTable === field.fieldname
  );
}

/** Whether a file must give the field: a required field the server has no default for. */
function isFilledByUser(field: Field): boolean {
  return !!field.required && (field.default ?? '') === '';
}

/**
 * The column Frappe's Data Import reads a template field from. Frappe names
 * numbered documents and rows itself, so their names are not imported: a
 * numbered document's name only groups its rows.
 */
function getImportColumnKey(
  field: TemplateField,
  schema: Schema
): string | null {
  if (field.parentSchemaChildField) {
    // Frappe would keep a row ID from the file as the row's name; Books never saved it.
    return field.fieldname === 'name'
      ? null
      : `${field.parentSchemaChildField.fieldname}.${field.fieldname}`;
  }

  if (field.fieldname !== 'name') {
    return field.fieldname;
  }

  return schema.naming === 'manual' ? 'name' : null;
}
