/**
 * General purpose utils used by the frontend.
 */
import { t } from 'fyo';
import type { FrappeDoc } from 'src/frappe/document';
import {
  BaseError,
  DuplicateEntryError,
  LinkValidationError,
} from 'fyo/utils/errors';
import { Field, FieldType, FieldTypeEnum, NumberField } from 'schemas/types';
import { getSchema, toSchemaName } from 'src/frappe/registry';

export function fuzzyMatch(input: string, target: string) {
  const keywordLetters = [...input];
  const candidateLetters = [...target];

  let keywordLetter = keywordLetters.shift();
  let candidateLetter = candidateLetters.shift();

  let isMatch = true;
  let distance = 0;

  while (keywordLetter && candidateLetter) {
    if (keywordLetter === candidateLetter) {
      keywordLetter = keywordLetters.shift();
    } else if (keywordLetter.toLowerCase() === candidateLetter.toLowerCase()) {
      keywordLetter = keywordLetters.shift();
      distance += 0.5;
    } else {
      distance += 1;
    }

    candidateLetter = candidateLetters.shift();
  }

  if (keywordLetter !== undefined) {
    distance = Number.MAX_SAFE_INTEGER;
    isMatch = false;
  } else {
    distance += candidateLetters.length;
  }

  const isPrefix = target.toLowerCase().startsWith(input.toLowerCase());
  return { isMatch, isPrefix, distance };
}

type FuzzyMatch = ReturnType<typeof fuzzyMatch>;

/** Orders matches as Frappe's link search does: those that start with the text first, then the closest. */
export function compareFuzzyMatches(left: FuzzyMatch, right: FuzzyMatch) {
  return (
    Number(right.isPrefix) - Number(left.isPrefix) ||
    left.distance - right.distance
  );
}

/** The closest fuzzy match of `keyword` among an item's values. */
export function getBestFuzzyMatch(keyword: string, values: unknown[]) {
  return values
    .filter((value) => value !== undefined && value !== null && String(value))
    .map((value) => fuzzyMatch(keyword, String(value)))
    .reduce(
      (best, match) => (compareFuzzyMatches(match, best) < 0 ? match : best),
      { isMatch: false, isPrefix: false, distance: Number.MAX_SAFE_INTEGER }
    );
}

/** Items by how closely `keyword` fuzzy matches them; `onlyMatches` drops the rest. */
export function sortByFuzzyMatch<T>(
  keyword: string,
  items: T[],
  getValues: (item: T) => unknown[],
  onlyMatches = false
): T[] {
  if (!keyword) {
    return items;
  }

  return items
    .map((item) => ({ item, ...getBestFuzzyMatch(keyword, getValues(item)) }))
    .filter(({ isMatch }) => isMatch || !onlyMatches)
    .sort(compareFuzzyMatches)
    .map(({ item }) => item);
}

/** Link options load a page at a time, as Frappe's link search returns them. */
export const LINK_PAGE_LENGTH = 50;

/** The record Frappe's link check names, as "Delivery Note SHPM-1001", from its "is linked with <doctype> <a>name</a>". */
function getLinkedRecord(message: string): string | undefined {
  const match = /is linked with (.+?) <a [^>]*>([^<]+)<\/a>/.exec(message);
  if (!match) {
    return;
  }

  const [, doctype, linkedName] = match;
  const schemaName = toSchemaName(doctype);
  const label = (schemaName && getSchema(schemaName)?.label) || doctype;
  return `${label} ${linkedName}`;
}

export function getErrorMessage(e: Error, doc?: FrappeDoc): string {
  const errorMessage = e.message || t`An error occurred.`;

  let { schemaName, name } = doc ?? {};
  if (!doc) {
    schemaName = (e as BaseError).more?.schemaName as string | undefined;
    name = (e as BaseError).more?.value as string | undefined;
  }

  if (!schemaName || !name) {
    return errorMessage;
  }

  const label = getSchema(schemaName)?.label ?? schemaName;
  if (e instanceof LinkValidationError) {
    // A message other than Frappe's link check, such as a return to cancel first, says it best.
    const linked = getLinkedRecord(errorMessage);
    return linked ? t`${label} ${name} is linked with ${linked}.` : errorMessage;
  } else if (e instanceof DuplicateEntryError) {
    return t`${label} ${name} already exists.`;
  }

  return errorMessage;
}

export function isNumeric(
  fieldtype: FieldType
): fieldtype is NumberField['fieldtype'];
export function isNumeric(fieldtype: Field): fieldtype is NumberField;
export function isNumeric(
  fieldtype: Field | FieldType
): fieldtype is NumberField | NumberField['fieldtype'] {
  if (typeof fieldtype !== 'string') {
    fieldtype = fieldtype?.fieldtype;
  }

  const numericTypes: FieldType[] = [
    FieldTypeEnum.Int,
    FieldTypeEnum.Float,
    FieldTypeEnum.Currency,
  ];

  return numericTypes.includes(fieldtype);
}
