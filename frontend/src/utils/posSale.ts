import type { SalesInvoice } from 'models/invoices/SalesInvoice';
import { ModelNameEnum } from 'models/types';
import { getFrappeDoc, getMappedDoc, newFrappeDoc } from 'src/frappe/documents';
import { fyo } from 'src/initFyo';
import { computed, reactive, shallowRef, type InjectionKey } from 'vue';
import { isSaleReady, validatePOSCheckout } from './pos';
import { queueCartChange, whenCartSettled } from './posCart';
import {
  usePOSCheckout,
  type POSCheckout,
  type POSCheckoutResult,
} from './posCheckout';
import {
  canApplyCoupon,
  canRedeemLoyalty,
  isCouponOffered,
  isLoyaltyOffered,
  isPriceListOffered,
} from './posDiscounts';
import type { POSPermissions } from './posSetup';

/** A step after a sale is saved or submitted, like printing it; its failure only warns. */
export type AfterCommit = () => Promise<unknown>;

/** The POS sale the cashier works on, its checkout, and the moves from one sale to the next. */
export interface POSSale {
  readonly sale: SalesInvoice;
  readonly checkout: POSCheckout;
  /** It has items and a customer, which hold and pay need. */
  readonly isReady: boolean;
  /** Which discounts the POS offers on the sale. */
  readonly offers: { coupon: boolean; loyalty: boolean; priceList: boolean };
  readonly canApplyCoupon: boolean;
  readonly canRedeemLoyalty: boolean;
  /** A new sale; its preview picks the POS customer. */
  startSale(): Promise<void>;
  /** An empty customer is the POS customer again, at once. */
  setCustomer(customer: string): Promise<void>;
  /** Opens a held or submitted sale, as saved. */
  resume(name: string): Promise<void>;
  /** A return of a submitted sale. */
  startReturn(invoice: string): Promise<void>;
  /** Saves a ready draft and starts the next sale; false when it held nothing. */
  hold(): Promise<boolean>;
  /** Submits or pays the sale, runs `afterCommit` and starts the next sale. */
  checkOut(
    pay: boolean,
    afterCommit?: AfterCommit[]
  ): Promise<POSCheckoutResult>;
}

export const posSaleKey = Symbol('posSale') as InjectionKey<POSSale>;

/** The POS sale, with what `getPermissions` lets the cashier use. Its actions only throw; a done sale's later failures warn. */
export function usePOSSale(getPermissions: () => POSPermissions): POSSale {
  // Docs are reactive themselves; the ref follows which sale is open.
  const sale = shallowRef({} as SalesInvoice);
  const checkout = usePOSCheckout(() => sale.value);

  function open(next: SalesInvoice) {
    sale.value = next;
    checkout.reset();
  }

  async function startSale() {
    open(
      newFrappeDoc(ModelNameEnum.SalesInvoice, { is_pos: true }) as SalesInvoice
    );
    await sale.value.preview();
  }

  /** Runs `steps` after `done` was saved or submitted, then starts the next sale; `done` stays done whatever fails. */
  async function startNextSale(
    done: SalesInvoice,
    action: 'save' | 'submit',
    steps: AfterCommit[] = []
  ) {
    const errors: unknown[] = [];
    // A sale the cashier opened meanwhile stays open.
    const startNext = async () => {
      if (sale.value === done) {
        await startSale();
      }
    };
    for (const step of [...steps, startNext]) {
      await step().catch((error: unknown) => errors.push(error));
    }

    if (errors.length) {
      fyo.reportDocumentActionWarning(done, action, errors);
    }
  }

  const posSale = reactive({
    sale: computed(() => sale.value),
    checkout,
    isReady: computed(() => isSaleReady(sale.value)),
    offers: computed(() => ({
      coupon: isCouponOffered(sale.value, getPermissions()),
      loyalty: isLoyaltyOffered(sale.value),
      priceList: isPriceListOffered(sale.value),
    })),
    canApplyCoupon: computed(() =>
      canApplyCoupon(sale.value, getPermissions())
    ),
    canRedeemLoyalty: computed(() => canRedeemLoyalty(sale.value)),
    startSale,
    setCustomer(customer: string) {
      const doc = sale.value;
      // It waits for the cart's edits, so its preview cannot apply one a
      // check is about to refuse.
      return queueCartChange(doc, async () => {
        if (customer) {
          await doc.set('customer', customer);
          return;
        }

        // A customer is required, so the server fills the POS customer.
        await doc.clearForServer(['customer']);
      });
    },
    async resume(name: string) {
      const doc = (await getFrappeDoc(
        ModelNameEnum.SalesInvoice,
        name
      )) as SalesInvoice;
      // A sale left with unsaved edits reopens as saved.
      if (doc.dirty) {
        await doc.load();
      }

      open(doc);
      // A held sale's points are counted again; no preview runs as it opens.
      await doc.loadLoyaltyPoints();
    },
    async startReturn(invoice: string) {
      const original = await getFrappeDoc(ModelNameEnum.SalesInvoice, invoice);
      open(
        (await getMappedDoc(
          original,
          ModelNameEnum.SalesInvoice,
          'make_return'
        )) as SalesInvoice
      );
    },
    async hold() {
      const held = sale.value;
      await whenCartSettled(held);
      if (!isSaleReady(held) || held.isSubmitted) {
        return false;
      }

      await validatePOSCheckout(held);
      await held.sync();
      await startNextSale(held, 'save');
      return true;
    },
    async checkOut(pay: boolean, afterCommit: AfterCommit[] = []) {
      const done = sale.value;
      const result = await checkout.checkout({ pay });
      await startNextSale(done, 'submit', afterCommit);
      return result;
    },
  });
  return posSale as POSSale;
}
