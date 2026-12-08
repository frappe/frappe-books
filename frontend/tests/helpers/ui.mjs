import { after } from 'node:test';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';
import { build } from 'esbuild';

const directory = await mkdtemp(path.join(tmpdir(), 'books-ui-tests-'));
after(() => rm(directory, { recursive: true, force: true }));
const output = path.join(directory, 'ui.cjs');
const frontend = fileURLToPath(new URL('../..', import.meta.url));
await build({
  absWorkingDir: frontend,
  stdin: {
    contents: `
      export { commonDocCancel, commonDocDelete, commonDocSubmit, deleteDocWithPrompt, getActionsForDoc, getGroupedActionsForDoc } from './src/utils/docActions';
      export { getFieldsGroupedByTabAndSection } from './src/utils/ui';
      export { dialog, toast } from 'frappe-ui';
      export { default as router } from 'src/router';
      export { historyState } from './src/utils/refs';
      export { FrappeDoc } from './src/frappe/document';
      export { setPreviewScheduler } from './src/frappe/preview';
      export { registerFrappeModels } from './src/frappe/doctypes';
      export { newFrappeDoc } from './src/frappe/documents';
      export { frappeModels } from './models';
      export { loadFrappeDocTypes } from './src/frappe/registry';
      export { Search } from './src/utils/search';
      export { getErrorMessage, sortByFuzzyMatch } from './src/utils';
      export { LinkValidationError, NotFoundError } from './fyo/utils/errors';
      export { handleErrorWithDialog } from './src/errorHandling';
      export { fyo } from './src/initFyo';
      export { latinDigitsLocale, parseNumber } from './fyo/utils/format';
      export { default as FilterLinkInput } from './src/components/FilterLinkInput.vue';
      export { default as FilterValueInput } from './src/components/FilterValueInput.vue';
      export { default as StatusPill } from './src/components/StatusPill.vue';
      export { default as Currency } from './src/components/Controls/Currency.vue';
      export { default as Float } from './src/components/Controls/Float.vue';
      export { default as Int } from './src/components/Controls/Int.vue';
      export { default as ExchangeRate } from './src/components/Controls/ExchangeRate.vue';
      export { default as Select } from './src/components/Controls/Select.vue';
      export { default as AutoComplete } from './src/components/Controls/AutoComplete.vue';
      export { default as Color } from './src/components/Controls/Color.vue';
      export { default as Link } from './src/components/Controls/Link.vue';
      export { default as MultiLabelLink } from './src/components/Controls/MultiLabelLink.vue';
      export { default as GetStarted } from './src/pages/GetStarted.vue';
      export { default as ReportPrintView } from './src/pages/PrintView/ReportPrintView.vue';
      export { default as ReportPage } from './src/pages/Report.vue';
      export { default as BaseDashboardChart } from './src/pages/Dashboard/BaseDashboardChart.vue';
      export { default as Paginator } from './src/components/Paginator.vue';
      export { default as ChartOfAccounts } from './src/pages/ChartOfAccounts.vue';
    `,
    resolveDir: frontend,
  },
  bundle: true,
  platform: 'node',
  format: 'cjs',
  outfile: output,
  plugins: [
    {
      name: 'browser-boundaries',
      setup(builder) {
        builder.onResolve({ filter: /^src\/router$/ }, () => ({
          path: 'router',
          namespace: 'stub',
        }));
        builder.onLoad({ filter: /.*/, namespace: 'stub' }, () => ({
          contents: 'export default {}',
        }));
        // Components under test keep their script; the rest are stubs.
        const tested =
          /\/(FilterLinkInput|FilterValueInput|Link|MultiLabelLink|GetStarted|ReportPrintView|pages\/Report|pages\/ChartOfAccounts|BaseDashboardChart|Paginator|StatusPill|Currency|Float|Int|ExchangeRate|Controls\/Select|Controls\/AutoComplete|Controls\/Color)\.vue$/;
        builder.onLoad({ filter: tested }, async (args) => ({
          contents: (await readFile(args.path, 'utf8')).match(
            /<script[^>]*>([\s\S]*?)<\/script>/
          )[1],
          loader: 'ts',
        }));
        builder.onLoad({ filter: /\.vue$/ }, () => ({
          contents: 'export default {}',
        }));
      },
    },
  ],
  loader: { '.svg': 'dataurl', '.png': 'dataurl', '.css': 'empty' },
});
globalThis.history = { state: null };
export const {
  commonDocCancel,
  commonDocDelete,
  commonDocSubmit,
  deleteDocWithPrompt,
  getActionsForDoc,
  getGroupedActionsForDoc,
  dialog,
  toast,
  router,
  historyState,
  FrappeDoc,
  setPreviewScheduler,
  registerFrappeModels,
  newFrappeDoc,
  frappeModels,
  loadFrappeDocTypes,
  getFieldsGroupedByTabAndSection,
  Search,
  getErrorMessage,
  LinkValidationError,
  NotFoundError,
  handleErrorWithDialog,
  sortByFuzzyMatch,
  fyo,
  latinDigitsLocale,
  parseNumber,
  FilterLinkInput,
  FilterValueInput,
  StatusPill,
  Currency,
  Float,
  Int,
  ExchangeRate,
  Select,
  AutoComplete,
  Color,
  Link,
  MultiLabelLink,
  GetStarted,
  ReportPrintView,
  ReportPage,
  BaseDashboardChart,
  Paginator,
  ChartOfAccounts,
} = createRequire(import.meta.url)(output);

// No scheduled preview runs by itself, so none reaches a later test's stub.
setPreviewScheduler(() => () => undefined);
