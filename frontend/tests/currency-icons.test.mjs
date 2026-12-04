import assert from 'node:assert/strict';
import { readdir, readFile } from 'node:fs/promises';
import path from 'node:path';
import { test } from 'node:test';
import { fileURLToPath } from 'node:url';
import { ChartOfAccounts } from './helpers/ui.mjs';

const frontend = fileURLToPath(new URL('..', import.meta.url));

test('each root account shows an icon of its root type, none a rupee', () => {
  const icons = [
    'Application of Funds (Assets)',
    'Source of Funds (Liabilities)',
    'Equity',
    'Income',
    'Expenses',
  ].map((name) => ChartOfAccounts.methods.getAccountIconName(true, name));

  assert.equal(new Set(icons).size, icons.length);
  assert.ok(!icons.includes('lucide-folder'));
  assert.ok(icons.every((icon) => !icon.includes('rupee')));
});

test('only the GST menu of an Indian company shows a rupee icon', async () => {
  const files = [
    ...(await readdir(path.join(frontend, 'src'), { recursive: true })).map(
      (file) => path.join('src', file)
    ),
    ...(await readdir(path.join(frontend, 'models'), { recursive: true })).map(
      (file) => path.join('models', file)
    ),
  ].filter((file) => /\.(ts|vue)$/.test(file));
  const withRupee = [];
  for (const file of files) {
    const source = await readFile(path.join(frontend, file), 'utf8');
    if (source.includes('indian-rupee')) {
      withRupee.push(file);
    }
  }

  assert.deepEqual(withRupee, [path.join('src', 'utils', 'sidebarConfig.ts')]);
});
