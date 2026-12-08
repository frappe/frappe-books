/** Labels of the values a print format can show: a table is a list of its row's labels. */
export type PrintHints = {
  [key: string]: string | PrintHints | PrintHints[];
};

/** The template name that a `.template.html` or `.html` file name gives. */
export function getTemplateNameFromFile(fileName: string): string | null {
  const name = fileName.replace(/(\.template)?\.html$/, '');
  return name && name !== fileName ? name : null;
}

/** A print as Frappe renders it: the body HTML and its stylesheet. */
export type PrintHTML = { html: string | null; style: string };

// Frappe's print format builder renders whole documents that show the page on a
// gray screen; the print sheet is the page already.
const SHEET_STYLE =
  '<style>@media screen { html { background: none; } body { margin: 0; box-shadow: none; } }</style>';

// The print sheet runs no scripts, so a print's scripts go rather than log blocked errors.
const SCRIPTS = /<script\b[\s\S]*?<\/script>/gi;

/** A page for a print, styled the way Frappe's print view styles it. */
export function getPrintDocument(print: PrintHTML): string {
  const html = (print.html ?? '').replace(SCRIPTS, '');
  if (/^\s*<!DOCTYPE/i.test(html)) {
    return html.replace('</head>', `${SHEET_STYLE}</head>`);
  }

  const boot = window.frappe?.boot;
  const direction = boot?.layout_direction === 'rtl' ? 'rtl' : 'ltr';
  const stylesheet = boot?.books?.print_style;
  const link = stylesheet ? `<link rel="stylesheet" href="${stylesheet}">` : '';
  return (
    `<!DOCTYPE html><html lang="${boot?.lang ?? 'en'}" dir="${direction}">` +
    `<head><meta charset="utf-8">${link}<style>${print.style}</style></head>` +
    `<body><div class="print-format">${html}</div></body></html>`
  );
}

export const baseTemplate = `{%- set print = get_print_settings() -%}
<style>
  .template table { width: 100%; border-bottom: 1px solid #ededed; }
  .template td { padding: 16px; font-size: 24px; font-weight: bold; }
  .template p { padding: 16px; color: #525252; }
</style>
<main class="template">

  <!-- Edit This Code -->
  <table>
    <tr>
      <td style="color: {{ print.color }}">{{ print.company_name }}</td>
      <td style="text-align: right">{{ doc.name }}</td>
    </tr>
  </table>

  <p>
    Edit the code in the Template Editor on the right
    to create your own personalized custom template.
  </p>

</main>
`;
