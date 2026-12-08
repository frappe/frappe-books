/** A page's size in cm. */
export type PageSize = { width: number; height: number };

/** Named paper sizes. */
export const paperSizes = {
  A0: { width: 84.1, height: 118.9 },
  A1: { width: 59.4, height: 84.1 },
  A2: { width: 42, height: 59.4 },
  A3: { width: 29.7, height: 42 },
  A4: { width: 21, height: 29.7 },
  A5: { width: 14.8, height: 21 },
  A6: { width: 10.5, height: 14.8 },
  A7: { width: 7.4, height: 10.5 },
  A8: { width: 5.2, height: 7.4 },
  A9: { width: 3.7, height: 5.2 },
  B0: { width: 100, height: 141.4 },
  B1: { width: 70.7, height: 100 },
  B2: { width: 50, height: 70.7 },
  B3: { width: 35.3, height: 50 },
  B4: { width: 25, height: 35.3 },
  B5: { width: 17.6, height: 25 },
  B6: { width: 12.5, height: 17.6 },
  B7: { width: 8.8, height: 12.5 },
  B8: { width: 6.2, height: 8.8 },
  B9: { width: 4.4, height: 6.2 },
  POS: { width: 8, height: 22 },
  Letter: { width: 21.59, height: 27.94 },
  Legal: { width: 21.59, height: 35.56 },
  Executive: { width: 19.05, height: 25.4 },
  C5E: { width: 16.3, height: 22.9 },
  Comm10: { width: 10.5, height: 24.1 },
  DLE: { width: 11, height: 22 },
  Folio: { width: 21, height: 33 },
  Ledger: { width: 43.2, height: 27.9 },
  Tabloid: { width: 27.9, height: 43.2 },
} satisfies Record<string, PageSize>;

export type PaperSize = keyof typeof paperSizes;

export const defaultPageSize: PageSize = paperSizes.A4;

const PAGE_SIZE = /@page\s*\{[^}]*size:\s*([\d.]+)cm\s+([\d.]+)cm/;
const PAGE_RULES = /@page\s*\{[^}]*\}|\.print-format\s*\{[^}]*\}/g;

/** The name of the paper of this size, if it has one. */
export function getPaperSize({
  width,
  height,
}: PageSize): PaperSize | undefined {
  return (Object.keys(paperSizes) as PaperSize[]).find(
    (name) =>
      paperSizes[name].width === width && paperSizes[name].height === height
  );
}

/** The size turned to landscape or portrait. */
export function orient(size: PageSize, isLandscape: boolean): PageSize {
  const [short, long] = [size.width, size.height].sort((a, b) => a - b);
  return isLandscape
    ? { width: long, height: short }
    : { width: short, height: long };
}

/** The page size a print format's CSS sets, or A4. */
export function getPageSize(css?: string | null): PageSize {
  const match = css?.match(PAGE_SIZE);
  if (!match) {
    return defaultPageSize;
  }

  return { width: Number(match[1]), height: Number(match[2]) };
}

/** The CSS with its page rules replaced by ones for `size`. */
export function setPageSize(css: string | undefined, size: PageSize): string {
  const rest = (css ?? '').replace(PAGE_RULES, '').trim();
  return [rest, getPageCSS(size)].filter(Boolean).join('\n');
}

/** Page rules for a borderless page, for the browser's print dialog and Frappe's PDF generators. */
export function getPageCSS(size: PageSize): string {
  return [getPrintPageCSS(size), getPDFPageCSS(size)].join('\n');
}

/** The `@page` rule the browser's print dialog reads. */
export function getPrintPageCSS({ width, height }: PageSize): string {
  return `@page { size: ${width}cm ${height}cm; margin: 0; }`;
}

/** The `.print-format` rule Frappe's PDF generators read the page from. */
export function getPDFPageCSS({ width, height }: PageSize): string {
  return (
    `.print-format { page-size: Custom; page-width: ${width}cm; page-height: ${height}cm; ` +
    'margin: 0; margin-top: 0mm; margin-bottom: 0mm; margin-left: 0mm; margin-right: 0mm; padding: 0; }'
  );
}
