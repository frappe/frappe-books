import { t } from 'fyo';
import { getErrorMessage } from './index';
import type { DocValue } from 'fyo/core/types';
import { ValidationError } from 'fyo/utils/errors';
import { POSProfile } from 'models/baseModels/POSProfile/PosProfile';
import { ModelNameEnum } from 'models/types';
import type { Money } from 'pesa';
import type { InjectionKey, Ref } from 'vue';
import { ItemVisibility } from 'src/components/POS/types';
import { getFrappeDoc } from 'src/frappe/documents';
import { fyo } from 'src/initFyo';
import { call } from 'src/web/api';
import { showToast } from './interactive';

export type POSPermissions = {
  canChangeRate: boolean;
  canEditDiscount: boolean;
  /** Coupons work through pricing rules, which a profile may ignore. */
  canUseCoupons: boolean;
};

/** What the POS page's profile lets its cart rows change. */
export const posPermissionsKey = Symbol('posPermissions') as InjectionKey<
  Readonly<Ref<POSPermissions>>
>;

/** A POS screen preference, like a button colour: of POS Settings, else Defaults. */
export function getPOSPreference(fieldname: string): DocValue {
  return (fyo.singles.POSSettings?.[fieldname] ??
    fyo.singles.Defaults?.[fieldname]) as DocValue;
}

/** The notes and coins the POS counts cash in. */
export function getCashDenominations(): Money[] {
  return (fyo.singles.Defaults?.pos_cash_denominations ?? [])
    .map(({ denomination }) => denomination)
    .filter((denomination): denomination is Money => !!denomination);
}

const GET_POS_PROFILE =
  'frappe_books.frappe_books.doctype.books_pos_opening_entry.books_pos_opening_entry.get_pos_profile';

/** The name of the POS profile the user's sales use: their shift's, else POS Settings'. */
export async function getPOSProfileName(): Promise<string | null> {
  return await call<string | null>(GET_POS_PROFILE);
}

/** The POS profile the user's sales use. */
export async function getPOSProfile(): Promise<POSProfile | undefined> {
  const name = await getPOSProfileName();
  if (!name) {
    return undefined;
  }

  return (await getFrappeDoc(ModelNameEnum.POSProfile, name)) as POSProfile;
}

/**
 * A POS setting as the server's `pos_setting` reads it: all from the POS
 * profile when there is one, else all from POS Settings.
 */
export function getPOSSetting(
  profile: POSProfile | null | undefined,
  fieldname: string
): DocValue {
  return (profile ?? fyo.singles.POSSettings)?.[fieldname] as DocValue;
}

/** What the POS profile, else POS Settings, lets the cashier change. */
export function getPOSPermissions(profile?: POSProfile | null): POSPermissions {
  return {
    canChangeRate: !!getPOSSetting(profile, 'allow_rate_change'),
    canEditDiscount: !!getPOSSetting(profile, 'allow_discount_change'),
    canUseCoupons: !getPOSSetting(profile, 'ignore_pricing_rule'),
  };
}

/** The items the POS lists. */
export function getItemVisibility(profile?: POSProfile | null): ItemVisibility {
  return getPOSSetting(profile, 'item_visibility') as ItemVisibility;
}

/** The warehouse a sale ships from: the profile's, else POS Settings', as on the server. */
export function getPOSWarehouse(
  profile?: POSProfile | null
): string | undefined {
  return profile?.warehouse || fyo.singles.POSSettings?.warehouse;
}

/** A POS button's colour, shown only: the profile's, else the POS preference. */
export function getPOSButtonColour(
  profile: POSProfile | null | undefined,
  action: string
): string {
  const fieldname = `${action}_button_colour`;
  return String(profile?.[fieldname] || getPOSPreference(fieldname) || '');
}

/** Warns of POS settings that a sale needs. */
export function validateIsPosSettingsSet(profile?: POSProfile | null) {
  try {
    if (!getPOSWarehouse(profile)) {
      throw new ValidationError(
        t`POS Warehouse is not set. Please set it on POS Settings`
      );
    }

    const cashAccount = fyo.singles.POSSettings?.cash_account;
    if (!cashAccount) {
      throw new ValidationError(
        t`POS Counter Cash Account is not set. Please set it on POS Settings`
      );
    }

    const writeOffAccount = fyo.singles.POSSettings?.write_off_account;
    if (!writeOffAccount) {
      throw new ValidationError(
        t`POS Write Off Account is not set. Please set it on POS Settings`
      );
    }
  } catch (error) {
    showToast({
      type: 'error',
      message: getErrorMessage(error as Error),
      duration: 'long',
    });
  }
}
