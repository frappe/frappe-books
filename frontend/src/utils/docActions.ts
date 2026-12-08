/**
 * A document's actions as a form offers them: save, submit, cancel, delete and
 * the model's own, with their prompts and toasts.
 */
import { t } from 'fyo';
import { Action } from 'fyo/model/types';
import { getActions } from 'fyo/utils';
import { canOpenLedger, getLedgerLink } from 'models/helpers';
import { ModelNameEnum } from 'models/types';
import { handleErrorWithDialog } from 'src/errorHandling';
import type { FrappeDoc, SubmitWarning } from 'src/frappe/document';
import { newFrappeDoc } from 'src/frappe/documents';
import { fyo } from 'src/initFyo';
import router from 'src/router';
import { call } from 'src/web/api';
import type { LinkedDoc } from 'utils/db/types';
import { showDialog, showToast } from './interactive';
import { historyState } from './refs';
import { ActionGroup, ToastOptions } from './types';
import type { DropdownOptions } from 'frappe-ui';
import { getFormRoute, routeTo } from './ui';

export async function deleteDocWithPrompt(doc: FrappeDoc) {
  let detail = t`This action is permanent.`;
  // A submitted document cannot be deleted; a cancelled one takes its entries along.
  const hasEntries =
    doc.isTransactional || stockSchemas.includes(doc.schemaName);
  if (hasEntries && doc.isCancelled) {
    detail = t`This action is permanent and will delete associated ledger entries.`;
  }

  return (await showDialog({
    title: t`Delete ${getDocReferenceLabel(doc)}?`,
    detail,
    destructive: true,
    buttons: [
      {
        label: t`Delete`,
        async action() {
          try {
            await doc.delete();
          } catch (err) {
            await handleErrorWithDialog(err as Error, doc, true);
            return false;
          }

          return true;
        },
        isPrimary: true,
      },
      {
        label: t`Keep ${doc.typeLabel}`,
        action() {
          return false;
        },
        isEscape: true,
      },
    ],
  })) as boolean;
}

export async function cancelDocWithPrompt(
  doc: FrappeDoc,
  linkedDocs: LinkedDoc[]
) {
  return (await showDialog({
    title: t`Cancel ${getDocReferenceLabel(doc)}?`,
    detail: getCancelDetail(linkedDocs),
    type: 'warning',
    // Buttons name the outcome: "Cancel" alone could mean either answer.
    buttons: [
      {
        label: t`Cancel ${doc.typeLabel}`,
        async action() {
          try {
            await doc.cancel(linkedDocs);
          } catch (err) {
            await handleErrorWithDialog(err as Error, doc, true);
            return false;
          }

          return true;
        },
        isPrimary: true,
      },
      {
        label: t`Keep ${doc.typeLabel}`,
        action() {
          return false;
        },
        isEscape: true,
      },
    ],
  })) as boolean;
}

/** The submitted documents that cancelling `doc` also cancels: an invoice's payments. */
async function getDocsToCancel(doc: FrappeDoc): Promise<LinkedDoc[]> {
  if (!['SalesInvoice', 'PurchaseInvoice'].includes(doc.schemaName)) {
    return [];
  }

  return await getInvoicePayments(doc);
}

/** The submitted payments that cancelling the invoice `doc` also cancels. */
async function getInvoicePayments(doc: FrappeDoc): Promise<LinkedDoc[]> {
  return await call('frappe_books.accounting.invoice.get_payments_to_cancel', {
    doctype: fyo.store.permissions?.doctypes[doc.schemaName],
    name: doc.name,
  });
}

function getCancelDetail(payments: LinkedDoc[]): string {
  const names = payments.map(({ name }) => name).join(', ');
  if (!payments.length) {
    return t`This action is permanent`;
  }

  if (payments.length === 1) {
    return t`This action is permanent and will cancel the following payment: ${names}`;
  }

  return t`This action is permanent and will cancel the following payments: ${names}`;
}

export function getActionsForDoc(doc?: FrappeDoc): Action[] {
  if (!doc) return [];

  const actions: Action[] = [
    ...getActions(doc),
    getDuplicateAction(doc),
    getNewAction(doc),
    getDeleteAction(doc),
    getCancelAction(doc),
  ];

  return actions
    .filter((d) => d.condition?.(doc) ?? true)
    .map((d) => {
      return {
        group: d.group,
        label: d.label,
        theme: d.theme,
        action: d.action,
        nextStep: d.nextStep,
      };
    });
}

/**
 * A document's actions in menu sections: each named group, then the
 * ungrouped actions, then the destructive ones, like Delete and Cancel.
 */
export function getGroupedActionsForDoc(doc?: FrappeDoc): ActionGroup[] {
  const actions = getActionsForDoc(doc);
  const isDestructive = (action: Action) => action.theme === 'red';
  const rest = actions.filter((action) => !isDestructive(action));
  const names = [...new Set(rest.map(({ group }) => group ?? ''))]
    .filter(Boolean)
    .sort();
  return [
    ...names.map((name) =>
      toActionGroup(
        name,
        rest.filter(({ group }) => group === name)
      )
    ),
    toActionGroup(
      '',
      rest.filter(({ group }) => !group)
    ),
    toActionGroup('', actions.filter(isDestructive)),
  ].filter((group) => group.actions.length);
}

/** Dropdown options with a section per group, headed by its name if it has one. */
export function toDropdownOptions(
  groups: ActionGroup[],
  run: (action: Action) => unknown
): DropdownOptions {
  return groups
    .filter((group) => group.actions.length)
    .map((group, index) => ({
      key: index,
      group: group.group,
      hideLabel: !group.group,
      options: group.actions.map((action) => ({
        label: action.label,
        theme: action.theme,
        onClick: () => run(action),
      })),
    }));
}

function toActionGroup(group: string, actions: Action[]): ActionGroup {
  return {
    group,
    label: actions[0]?.label ?? '',
    type: actions[0]?.type ?? 'secondary',
    actions,
  };
}

function getCancelAction(doc: FrappeDoc): Action {
  return {
    label: t`Cancel`,
    theme: 'red',
    condition: (doc: FrappeDoc) => doc.canCancel,
    async action() {
      await commonDocCancel(doc);
    },
  };
}

function getDeleteAction(doc: FrappeDoc): Action {
  return {
    label: t`Delete`,
    theme: 'red',
    condition: (doc: FrappeDoc) => doc.canDelete,
    async action() {
      await commonDocDelete(doc);
    },
  };
}

async function openEdit({ name, schemaName }: FrappeDoc) {
  if (!name) {
    return;
  }

  const route = getFormRoute(schemaName, name);
  return await routeTo(route);
}

function getDuplicateAction(doc: FrappeDoc): Action {
  const isSubmittable = !!doc.schema.isSubmittable;
  return {
    label: t`Duplicate`,
    group: t`Create`,
    condition: (doc: FrappeDoc) =>
      !!(
        ((isSubmittable && doc.submitted) || !isSubmittable) &&
        !doc.notInserted &&
        fyo.can(doc.schemaName, 'create')
      ),
    async action() {
      try {
        const dupe = await doc.duplicate();
        await openEdit(dupe);
      } catch (err) {
        await handleErrorWithDialog(err as Error, doc, true);
      }
    },
  };
}

function getNewAction(doc: FrappeDoc): Action {
  return {
    label: t`New entry`,
    group: t`Create`,
    // An unsaved document is already a new entry.
    condition: (doc: FrappeDoc) =>
      !doc.notInserted && fyo.can(doc.schemaName, 'create'),
    async action() {
      try {
        const newDoc = newFrappeDoc(doc.schemaName);
        await openEdit(newDoc);
      } catch (err) {
        await handleErrorWithDialog(err as Error, doc, true);
      }
    },
  };
}

export async function commonDocDelete(
  doc: FrappeDoc,
  routeBack = true
): Promise<boolean> {
  const res = await deleteDocWithPrompt(doc);
  if (!res) {
    return false;
  }

  showActionToast(doc, 'delete');
  if (routeBack) {
    await routeBackOr(`/list/${doc.schemaName}`);
  }
  return true;
}

/** Goes back within the app, or to `fallback` on a page opened by direct link. */
async function routeBackOr(fallback: string) {
  if (historyState.back) {
    router.back();
    return;
  }

  await router.replace(fallback);
}

export async function commonDocCancel(doc: FrappeDoc): Promise<boolean> {
  let linkedDocs: LinkedDoc[];
  try {
    // The server refuses here what blocks the cancellation, such as a submitted return.
    linkedDocs = await getDocsToCancel(doc);
  } catch (err) {
    await handleErrorWithDialog(err as Error, doc, true);
    return false;
  }

  const cancelled = await cancelDocWithPrompt(doc, linkedDocs);
  if (cancelled) {
    showActionToast(doc, 'cancel');
  }
  return cancelled;
}

export async function commonDocSync(doc: FrappeDoc): Promise<boolean> {
  try {
    await doc.sync();
  } catch (error) {
    await handleErrorWithDialog(error, doc, true);
    return false;
  }

  showActionToast(doc, 'sync');
  return true;
}

export async function commonDocSubmit(doc: FrappeDoc): Promise<boolean> {
  if (!(await confirmSubmitWarning(doc))) {
    return false;
  }

  const success = await showSubmitDialog(doc);
  if (!success) {
    return false;
  }

  showSubmitToast(doc);
  return true;
}

/** The model's warning before a submit; a Yes accepts it, a No stops the submit. */
async function confirmSubmitWarning(doc: FrappeDoc): Promise<boolean> {
  let warning: SubmitWarning | undefined;
  try {
    warning = await doc.getSubmitWarning();
  } catch (error) {
    await handleErrorWithDialog(error, doc, true);
    return false;
  }

  if (!warning) {
    return true;
  }

  const accept = async () => {
    await warning.accept();
    return true;
  };
  return (await showDialog({
    title: warning.title,
    type: 'warning',
    detail: warning.detail,
    buttons: [
      { label: t`Yes`, action: accept, isPrimary: true },
      { label: t`No`, action: () => false, isEscape: true },
    ],
  })) as boolean;
}

async function showSubmitDialog(doc: FrappeDoc) {
  const title = t`Submit ${getDocReferenceLabel(doc)}?`;
  const detail = getDocSubmitMessage(doc);

  let actionError: unknown;
  const yesAction = async () => {
    try {
      await doc.submit();
    } catch (error) {
      actionError = error;
      return false;
    }

    return true;
  };

  const buttons = [
    {
      label: t`Yes`,
      action: yesAction,
      isPrimary: true,
    },
    {
      label: t`No`,
      action: () => false,
      isEscape: true,
    },
  ];

  const dialogOptions = {
    title,
    detail,
    buttons,
  };

  const success = (await showDialog(dialogOptions)) as boolean;
  if (actionError) {
    // Show the error after the confirmation closes so it cannot offer a stale retry.
    await handleErrorWithDialog(actionError, doc, true);
  }

  return success;
}

function getDocSubmitMessage(doc: FrappeDoc): string {
  const question = t`Mark ${doc.schema.label} as submitted?`;
  return [question, doc.submitNote].filter(Boolean).join(' ');
}

function showActionToast(doc: FrappeDoc, type: 'sync' | 'cancel' | 'delete') {
  const label = getDocReferenceLabel(doc);
  const message = {
    sync: t`${label} saved`,
    cancel: t`${label} cancelled`,
    delete: t`${label} deleted`,
  }[type];

  showToast({ type: 'success', message, duration: 'short' });
}

function showSubmitToast(doc: FrappeDoc) {
  const label = getDocReferenceLabel(doc);
  const message = t`${label} submitted`;
  const toastOption: ToastOptions = {
    type: 'success',
    message,
    duration: 'long',
    ...getSubmitSuccessToastAction(doc),
  };
  showToast(toastOption);
}

// Documents that move stock; their submit toast opens their stock entries.
const stockSchemas: string[] = [
  ModelNameEnum.StockEntry,
  ModelNameEnum.DeliveryNote,
  ModelNameEnum.PurchaseReceipt,
];

function getSubmitSuccessToastAction(doc: FrappeDoc) {
  const isStockTransfer = stockSchemas.includes(doc.schemaName);

  if (isStockTransfer && canOpenLedger('StockLedger')) {
    return {
      async action() {
        const route = getLedgerLink(doc, 'StockLedger');
        await routeTo(route);
      },
      actionText: t`View stock ledger`,
    };
  }

  if (doc.isTransactional && canOpenLedger('GeneralLedger')) {
    return {
      async action() {
        const route = getLedgerLink(doc, 'GeneralLedger');
        await routeTo(route);
      },
      actionText: t`View ledger`,
    };
  }

  return {};
}

export function showCannotSaveOrSubmitToast(doc: FrappeDoc) {
  const label = getDocReferenceLabel(doc);
  let message = t`${label} already saved`;

  if (doc.schema.isSubmittable && doc.isSubmitted) {
    message = t`${label} already submitted`;
  }

  showToast({ type: 'warning', message, duration: 'short' });
}

export function showCannotCancelOrDeleteToast(doc: FrappeDoc) {
  const label = getDocReferenceLabel(doc);
  let message = t`${label} cannot be deleted`;
  if (doc.schema.isSubmittable && !doc.isCancelled) {
    message = t`${label} cannot be cancelled`;
  }

  showToast({ type: 'warning', message, duration: 'short' });
}

function getDocReferenceLabel(doc: FrappeDoc) {
  const label = doc.typeLabel;
  if (doc.schema.naming === 'random') {
    return label;
  }

  // The form's title, e.g. `Customer` for the Custom Form named `Books Customer`.
  return doc.formTitle || doc.name || label;
}
