import assert from 'node:assert/strict';
import { test } from 'node:test';
import {
  dialog,
  handleErrorWithDialog,
  toast,
  NotFoundError,
} from './helpers/ui.mjs';

test('an error shows in its dialog only, with no toast of its name', async () => {
  const dialogs = [];
  dialog.confirm = (options) => {
    dialogs.push(options.title);
    void options.onCancel();
  };
  const toasts = [];
  for (const type of ['error', 'info', 'success', 'warning']) {
    toast[type] = (message) => toasts.push(message);
  }

  await handleErrorWithDialog(
    new NotFoundError('Item Mocha not found'),
    undefined,
    true
  );

  assert.equal(dialogs.length, 1);
  assert.deepEqual(toasts, []);
});
