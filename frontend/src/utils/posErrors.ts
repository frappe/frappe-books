import { getErrorMessage } from './index';
import { showToast } from './interactive';

/** Refused cart changes share one toast, so repeated taps do not stack them. */
const CART_TOAST_ID = 'pos-item-error';

/** Shows why a POS action failed. */
export function reportPOSError(error: unknown) {
  showToast({ type: 'error', message: getErrorMessage(error as Error) });
}

/** Shows why the Cart refused a change. */
export function reportCartError(error: unknown) {
  showToast({
    id: CART_TOAST_ID,
    type: 'error',
    message: getErrorMessage(error as Error),
  });
}
