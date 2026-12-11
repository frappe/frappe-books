<template>
  <div class="flex flex-col" :class="isMobile ? 'min-h-full' : 'min-h-0'">
    <PageHeader :title="isMobile ? mobileTitle : t`Point of Sale`">
      <template v-if="isMobile && shift.isOpen" #mobile-prefix>
        <!-- PageHeaderBackButton's look; its click can't wait for the leave prompt. -->
        <FrappeButton
          variant="ghost"
          size="md"
          icon="lucide-chevron-left"
          class="rtl-rotate-180"
          :label="openPaymentModal ? t`Back` : t`Exit POS`"
          @click="openPaymentModal ? cancelPayment() : routeToSinvList()"
        />
      </template>
      <template v-if="shift.isOpen && !openPaymentModal" #mobile>
        <MobilePOSMenu
          v-model:open="isMenuOpen"
          :enable-returns="enableReturns"
          :applied-coupons-count="appliedCouponsCount"
          @select="openMenuAction"
        />
      </template>
      <template v-if="shiftSubtitle" #left>
        <!-- A tablet's header keeps its room for the title and actions. -->
        <FrappeBadge
          theme="green"
          :label="shiftSubtitle"
          class="max-lg:hidden"
        />
      </template>
      <POSHeaderActions
        :enable-returns="enableReturns"
        @held="toggleModal('SavedInvoice', true)"
        @return="toggleModal('ReturnSalesInvoice', true)"
        @invoices="routeToSinvList"
        @enquiry="toggleModal('ItemEnquiry', true)"
        @close-shift="toggleModal('ShiftClose')"
      />
    </PageHeader>
    <p
      v-if="isMobile && !openPaymentModal && shiftSubtitle"
      class="px-4 pt-3 text-md text-ink-gray-5"
    >
      {{ shiftSubtitle }}
    </p>
    <MobilePOS
      v-if="isMobile && !openPaymentModal"
      :items="filteredItems as POSItem[]"
      :search-term="itemSearchTerm"
      :item-group="selectedItemGroup"
      :total-quantity="totalQuantity"
      :disable-pay="disablePayButton"
      :scan-error="scanError"
      @search="handleItemSearch"
      @scan-start="scanError = ''"
      @scan="scanItem"
      @add-item="addItem"
      @set-item-group="setItemGroup"
      @set-customer="setCustomer"
      @hold="holdSale"
      @pay="handlePaymentAction"
    />
    <div v-else-if="!isMobile" class="flex min-h-0 flex-1">
      <main class="flex min-w-0 flex-1 flex-col">
        <POSItemPicker
          :items="filteredItems as POSItem[]"
          :search-items="items as POSItem[]"
          :search-term="itemSearchTerm"
          :item-group="selectedItemGroup"
          :table-view="tableView"
          @search="handleItemSearch"
          @set-item-group="setItemGroup"
          @add-item="addItem"
          @toggle-view="toggleView"
        />
      </main>

      <aside
        class="flex w-[24.5rem] shrink-0 flex-col border-s border-outline-gray-1"
        :aria-label="t`Cart`"
      >
        <div
          class="flex flex-col gap-2 border-b border-outline-gray-1 px-4 pb-3 pt-4"
        >
          <div class="flex h-6 items-center justify-between gap-2">
            <span class="truncate text-sm text-ink-gray-5">{{
              cartLabel
            }}</span>
            <FrappeButton
              v-if="sinvDoc.items?.length"
              size="xs"
              variant="ghost"
              icon-left="lucide-trash-2"
              :label="t`Clear cart`"
              @click="clearCart"
            />
          </div>
          <MultiLabelLink
            v-if="sinvDoc.fieldMap"
            class="w-full"
            secondary-link="mobile_no"
            :border="true"
            :value="sinvDoc.customer"
            :df="sinvDoc.fieldMap.customer"
            :show-clear-button="true"
            :read-only="sinvDoc.isSubmitted"
            @change="setCustomer"
          />
        </div>

        <SelectedItemTable
          :expanded-row="expandedRow"
          @expand="(name?: string) => (expandedRow = name)"
          @select="selectRow"
        />

        <div
          class="flex shrink-0 flex-col gap-3 border-t border-outline-gray-1 bg-surface-gray-1 px-4 pb-4 pt-3"
        >
          <POSPriceActions
            :applied-coupons-count="appliedCouponsCount"
            @open-coupon-code="openCouponCode"
            @open-loyalty-program="openLoyaltyProgram"
            @open-price-list="toggleModal('PriceList', true)"
          />
          <POSOrderSummary
            :sinv-doc="sinvDoc as SalesInvoice"
            :total-quantity="totalQuantity"
          />
          <POSInvoiceActions
            :disable-pay="disablePayButton"
            :is-return="!!sinvDoc.isReturn"
            :is-submitted="sinvDoc.isSubmitted"
            :grand-total="getAmountToPay(sinvDoc as SalesInvoice)"
            @save="holdSale"
            @pay="handlePaymentAction"
          />
        </div>
      </aside>
    </div>

    <OpenPOSShiftModal v-if="shift.isLoaded && !shift.isOpen" :shift="shift" />
    <ClosePOSShiftModal
      :open-modal="openShiftCloseModal"
      :shift="shift"
      @toggle-modal="toggleModal('ShiftClose', false)"
      @closed="closeShift"
    />
    <LoyaltyProgramModal
      :open-modal="openLoyaltyProgramModal"
      @toggle-modal="toggleModal('LoyaltyProgram', false)"
      @set-loyalty-points="setLoyaltyPoints"
    />
    <BatchSelectionModal
      :open-modal="openBatchSelectionModal"
      :item-code="selectedItemForBatch"
      @toggle-modal="toggleModal('BatchSelection', false)"
      @batch-selected="handleBatchSelected"
    />
    <SavedInvoiceModal
      :open-modal="openSavedInvoiceModal"
      @toggle-modal="toggleModal('SavedInvoice', false)"
      @selected-invoice-name="resumeSale"
    />
    <CouponCodeModal
      :open-modal="openCouponCodeModal"
      @toggle-modal="toggleModal('CouponCode', false)"
    />
    <PriceListModal
      :open-modal="openPriceListModal"
      @toggle-modal="toggleModal('PriceList', false)"
    />
    <ItemEnquiryModal
      v-if="fyo.isFeatureOn('enable_item_enquiry')"
      :open-modal="openItemEnquiryModal"
      :customer="sinvDoc.customer"
      @toggle-modal="toggleModal('ItemEnquiry', false)"
    />
    <PaymentModal
      ref="payment"
      :open-modal="openPaymentModal"
      :applied-coupons-count="appliedCouponsCount"
      @set-loyalty="setLoyalty"
      @apply-coupon="openCouponCode"
      @toggle-modal="toggleModal('Payment', false)"
      @create-transaction="createTransaction"
    />
    <ReturnSalesInvoiceModal
      :open-modal="openReturnSalesInvoiceModal"
      @selected-return-invoice="startReturn"
      @toggle-modal="toggleModal('ReturnSalesInvoice', false)"
    />
    <KeyboardModal
      v-if="selectedRow && keyboardField"
      :modal-status="openKeyboardModal"
      :selected-item-field="keyboardField"
      :selected-item-row="selectedRow as SalesInvoiceItem"
      @toggle-modal="toggleModal('Keyboard', false)"
    />
  </div>
</template>

<script lang="ts">
import {
  Badge as FrappeBadge,
  Button as FrappeButton,
  dialog,
} from 'frappe-ui';
import { t } from 'fyo';
import { DateTime } from 'luxon';
import { fyo } from 'src/initFyo';
import MobilePOS from './MobilePOS.vue';
import MobilePOSMenu from './MobilePOSMenu.vue';
import MultiLabelLink from 'src/components/Controls/MultiLabelLink.vue';
import POSItemPicker from 'src/components/POS/POSItemPicker.vue';
import POSOrderSummary from 'src/components/POS/POSOrderSummary.vue';
import POSInvoiceActions from 'src/components/POS/POSInvoiceActions.vue';
import POSHeaderActions from 'src/components/POS/POSHeaderActions.vue';
import POSPriceActions from 'src/components/POS/POSPriceActions.vue';
import SelectedItemTable from 'src/components/POS/SelectedItemTable.vue';
import PaymentModal from './PaymentModal.vue';
import KeyboardModal from './KeyboardModal.vue';
import PriceListModal from './PriceListModal.vue';
import CouponCodeModal from './CouponCodeModal.vue';
import ItemEnquiryModal from './ItemEnquiryModal.vue';
import SavedInvoiceModal from './SavedInvoiceModal.vue';
import OpenPOSShiftModal from './OpenPOSShiftModal.vue';
import ClosePOSShiftModal from './ClosePOSShiftModal.vue';
import BatchSelectionModal from './BatchSelectionModal.vue';
import LoyaltyProgramModal from './LoyaltyProgramModal.vue';
import ReturnSalesInvoiceModal from './ReturnSalesInvoiceModal.vue';
import { showDialog, showToast } from 'src/utils/interactive';
import { isMobile } from 'src/utils/viewport';
import { getPrintRoute, routeTo, toggleSidebar } from 'src/utils/ui';
import { shortcutsKey } from 'src/utils/injectionKeys';
import PageHeader from 'src/components/PageHeader.vue';
import { computed, defineComponent, inject, nextTick, shallowRef } from 'vue';
import { ModalName, modalNames } from 'src/components/POS/types';
import { reportCartError, reportPOSError } from 'src/utils/posErrors';
import { POSProfile } from 'models/baseModels/POSProfile/PosProfile';
import type { SalesInvoice } from 'models/invoices/SalesInvoice';
import type { SalesInvoiceItem } from 'models/invoices/InvoiceItem';
import {
  getPOSItemFilters,
  getPOSItemRecords,
  getListedPOSItems,
  isTypingInField,
  getQuickQtyBuffer,
  getAmountToPay,
  loadPricingRuleTitles,
} from 'src/utils/pos';
import { posCheckoutKey, type POSCheckoutResult } from 'src/utils/posCheckout';
import { redeemLoyaltyPoints } from 'src/utils/posDiscounts';
import {
  addToCart,
  getTotalQuantity,
  setCartQuantity,
  validateCartAddition,
  whenCartSettled,
  type CartAddition,
} from 'src/utils/posCart';
import { posSaleKey, usePOSSale } from 'src/utils/posSale';
import {
  getItemVisibility,
  getPOSPermissions,
  getPOSProfile,
  getPOSSetting,
  posPermissionsKey,
  validateIsPosSettingsSet,
} from 'src/utils/posSetup';
import { usePOSShift } from 'src/utils/posShift';
import { forgetFrappeDoc } from 'src/frappe/documents';
import { getItemQtyMap } from 'models/inventory/posStock';
import { POSItem, ItemQtyMap } from 'src/components/POS/types';
import { filterPOSItems, getScannedItem } from 'src/utils/posItemSearch';

const COMPONENT_NAME = 'POS';

export default defineComponent({
  name: 'POS',
  components: {
    FrappeBadge,
    FrappeButton,
    PageHeader,
    MobilePOS,
    MobilePOSMenu,
    POSHeaderActions,
    POSPriceActions,
    MultiLabelLink,
    POSItemPicker,
    POSOrderSummary,
    POSInvoiceActions,
    SelectedItemTable,
    PaymentModal,
    KeyboardModal,
    PriceListModal,
    CouponCodeModal,
    ItemEnquiryModal,
    SavedInvoiceModal,
    OpenPOSShiftModal,
    ClosePOSShiftModal,
    BatchSelectionModal,
    LoyaltyProgramModal,
    ReturnSalesInvoiceModal,
  },
  provide() {
    return {
      doc: computed(() => this.sinvDoc),
      isDiscountingEnabled: computed(() => this.isDiscountingEnabled),
      [posPermissionsKey]: computed(() => this.permissions),
      [posSaleKey]: this.posSale,
      [posCheckoutKey]: this.posSale.checkout,
    };
  },
  setup() {
    const posProfile = shallowRef<POSProfile | null>(null);
    const permissions = computed(() => getPOSPermissions(posProfile.value));
    return {
      isMobile,
      shortcuts: inject(shortcutsKey),
      shift: usePOSShift(),
      posProfile,
      permissions,
      posSale: usePOSSale(() => permissions.value),
    };
  },
  data() {
    return {
      tableView: true,

      items: [] as POSItem[],

      openPaymentModal: false,
      openKeyboardModal: false,
      openPriceListModal: false,
      openItemEnquiryModal: false,
      openCouponCodeModal: false,
      openShiftCloseModal: false,
      openSavedInvoiceModal: false,
      openLoyaltyProgramModal: false,
      openReturnSalesInvoiceModal: false,
      openBatchSelectionModal: false,
      isMenuOpen: false,

      itemSearchTerm: '',
      // Counts the cashier's search edits, so a scan clears only its own code.
      searchEdits: 0,
      selectedItemGroup: '',
      scanError: '',

      itemQtyMap: {} as ItemQtyMap,
      quickQtyActive: false,
      quickQtyBuffer: '' as string,
      selectedRow: null as SalesInvoiceItem | null,
      keyboardField: '',
      selectedItemForBatch: '' as string,
      pendingBatchItem: null as {
        item: POSItem;
        quantity: number;
        addition: CartAddition;
      } | null,
      expandedRow: undefined as string | undefined,
    };
  },
  computed: {
    /** Whether the shift is not loaded yet, closed or open. */
    shiftPhase(): 'loading' | 'closed' | 'open' {
      if (!this.shift.isLoaded) {
        return 'loading';
      }

      return this.shift.isOpen ? 'open' : 'closed';
    },
    sinvDoc(): SalesInvoice {
      return this.posSale.sale;
    },
    isDiscountingEnabled(): boolean {
      return fyo.isFeatureOn('enable_discounts_and_margin');
    },
    enableReturns(): boolean {
      return fyo.isFeatureOn('enable_invoice_returns');
    },
    filteredItems() {
      return filterPOSItems(this.items, this.itemSearchTerm);
    },
    totalQuantity(): number {
      return getTotalQuantity((this.sinvDoc.items ?? []) as SalesInvoiceItem[]);
    },
    mobileTitle(): string {
      if (!this.openPaymentModal) {
        return t`POS`;
      }

      return this.sinvDoc.isReturn ? t`Refund` : t`Payment`;
    },
    coupon(): { doc: SalesInvoice; code?: string } {
      const doc = this.sinvDoc as SalesInvoice;
      return { doc, code: doc.coupon_code };
    },
    appliedCouponsCount(): number {
      return this.sinvDoc.coupon_code ? 1 : 0;
    },
    /** The rules the cart rows got, which their labels name. */
    pricingRules(): string {
      return (this.sinvDoc.items ?? [])
        .map((row) => row.pricing_rules ?? '')
        .join('|');
    },
    cartLabel(): string {
      const name = this.sinvDoc.inserted ? this.sinvDoc.name : t`New sale`;
      const date = this.sinvDoc.posting_date
        ? fyo.format(this.sinvDoc.posting_date, 'Date')
        : '';
      return [name, date].filter(Boolean).join(' · ');
    },
    shiftSubtitle(): string {
      const openedAt = this.shift.openedAt;
      if (!openedAt) {
        return '';
      }

      const opened = DateTime.fromJSDate(openedAt);
      const time = opened.hasSame(DateTime.now(), 'day')
        ? opened.toLocaleString(DateTime.TIME_SIMPLE)
        : fyo.format(openedAt, 'Date');
      return t`Shift opened ${time}`;
    },
    disablePayButton(): boolean {
      return !this.posSale.isReady;
    },
  },
  watch: {
    /** A shift opened here loads the counter for its profile. */
    async shiftPhase(current: string, previous: string) {
      if (previous === 'closed' && current === 'open') {
        await this.loadCounter();
      }
    },
    /** A sale left unsaved is dropped, so leaving the page does not warn of it. */
    sinvDoc(_current: SalesInvoice, previous?: SalesInvoice) {
      if (previous?.notInserted) {
        forgetFrappeDoc(previous);
      }
    },
    pricingRules() {
      // A title that cannot be read leaves the row's fallback label.
      loadPricingRuleTitles(this.sinvDoc.items ?? []).catch(() => undefined);
    },
    /** A preview takes off a coupon the cart no longer allows; say which. */
    coupon(
      current: { doc: SalesInvoice; code?: string },
      previous: { doc: SalesInvoice; code?: string }
    ) {
      const isRemoved = !!previous.code && !current.code;
      if (
        current.doc !== previous.doc ||
        this.openCouponCodeModal ||
        !isRemoved
      ) {
        return;
      }

      showToast({
        id: 'pos-coupons-removed',
        type: 'warning',
        message: t`Coupon ${previous.code ?? ''} no longer applies, so it was removed.`,
      });
    },
  },

  // The page is kept alive, so it activates as it first opens too.
  async activated() {
    toggleSidebar(false);
    this.setShortcuts();
    this.addQuickQtyListeners();
    await this.loadPOS();
  },
  async beforeRouteLeave() {
    this.closeAllModals();
    await nextTick();
  },
  deactivated() {
    this.isMenuOpen = false;
    this.shortcuts?.delete(COMPONENT_NAME);
    toggleSidebar(true);
    this.removeQuickQtyListeners();
    this.closeAllModals();
  },
  methods: {
    /** Targets `row` for quick quantity; a `field` opens it in the keypad. */
    selectRow(row: SalesInvoiceItem, field = '') {
      this.selectedRow = row;
      this.keyboardField = field;
      this.openKeyboardModal = !!field;
    },
    addQuickQtyListeners() {
      window.addEventListener('keydown', this.onQuickQtyKeyDown);
      window.addEventListener('keyup', this.onQuickQtyKeyUp);
    },
    removeQuickQtyListeners() {
      window.removeEventListener('keydown', this.onQuickQtyKeyDown);
      window.removeEventListener('keyup', this.onQuickQtyKeyUp);
    },
    hasAnyOpenModal(): boolean {
      return modalNames.some((modal) => this[`open${modal}Modal`]);
    },
    /** Holding Q and typing digits sets the selected row's quantity. */
    onQuickQtyKeyDown(e: KeyboardEvent) {
      if (isTypingInField(e) || this.hasAnyOpenModal()) {
        return;
      }

      if (e.code === 'KeyQ' && !this.quickQtyActive) {
        this.quickQtyActive = true;
        this.quickQtyBuffer = '';
        return;
      }

      const buffer = this.quickQtyActive
        ? getQuickQtyBuffer(this.quickQtyBuffer, e.code)
        : undefined;
      if (buffer !== undefined) {
        this.quickQtyBuffer = buffer;
        e.preventDefault();
      }
    },
    async onQuickQtyKeyUp(e: KeyboardEvent) {
      if (e.code !== 'KeyQ' || !this.quickQtyActive) {
        return;
      }

      this.quickQtyActive = false;
      const buffer = this.quickQtyBuffer;
      this.quickQtyBuffer = '';
      const row = this.getQuickQtyRow();
      if (!buffer || !row) {
        return;
      }

      await setCartQuantity(row, Number(buffer)).catch(reportCartError);
    },
    /** The selected row, else the last row that is not a free item. */
    getQuickQtyRow(): SalesInvoiceItem | undefined {
      const items = (this.sinvDoc as SalesInvoice).items ?? [];
      const selected = this.selectedRow as SalesInvoiceItem | null;
      if (selected && items.includes(selected)) {
        return selected;
      }

      return items.filter((row) => !row.is_free_item).at(-1);
    },
    async setCustomer(value: string) {
      await this.posSale.setCustomer(value).catch(reportPOSError);
    },

    /** The shift, a new sale and the items. */
    async loadPOS() {
      const wasClosed = this.shiftPhase === 'closed';
      await this.shift.refresh();
      // A shift opened meanwhile loads the counter through `shiftPhase`.
      if (!(wasClosed && this.shiftPhase === 'open')) {
        await this.loadCounter();
      }
    },
    /** A new sale and the items, for the shift's profile. */
    async loadCounter() {
      await this.posSale.startSale().catch(reportPOSError);
      await this.loadPOSProfile();
      // A closed shift's cashier may still pick a profile with the settings.
      if (this.shift.isOpen) {
        validateIsPosSettingsSet(this.posProfile as POSProfile | null);
      }
      await this.setItemQtyMap();
      await this.setItems();
    },
    async loadPOSProfile() {
      this.posProfile = (await getPOSProfile()) ?? null;
    },

    async handleItemSearch(searchTerm: string | null, addItem = false) {
      const code = searchTerm ?? '';
      // An input's change event repeats its value.
      if (addItem || code !== this.itemSearchTerm) {
        this.searchEdits++;
      }
      this.itemSearchTerm = code;
      const edit = this.searchEdits;
      if (!addItem || !(await this.addScannedItem(code))) {
        return;
      }

      // Text typed or scanned meanwhile stays.
      if (this.searchEdits === edit) {
        this.itemSearchTerm = '';
      }
    },

    /** Adds the item a phone camera read, or says that none has the code. */
    async scanItem(code: string) {
      this.scanError = (await this.addScannedItem(code))
        ? ''
        : t`No item has the code or barcode ${code}`;
    },
    /** Adds the item `code` names to the sale; false when none has it. */
    async addScannedItem(code: string): Promise<boolean> {
      const sale = this.sinvDoc;
      const scanned = await getScannedItem(code, this.itemQtyMap);
      if (!scanned) {
        return false;
      }

      // A scan is for the sale it started in.
      if (this.sinvDoc === sale) {
        const { item, quantity, isStockQuantity } = scanned;
        await this.addItem(item, quantity, { isStockQuantity });
      }

      return true;
    },
    /** Closes the first open modal; false when none was open. */
    closeOpenModal(): boolean {
      const modal = modalNames.find((name) => this[`open${name}Modal`]);
      if (modal) {
        this[`open${modal}Modal`] = false;
      }

      return !!modal;
    },
    setShortcuts() {
      this.shortcuts?.shift.set(COMPONENT_NAME, ['KeyS'], async () => {
        await this.routeToSinvList();
      });

      this.shortcuts?.shift.set(COMPONENT_NAME, ['KeyV'], () => {
        this.toggleView();
      });

      this.shortcuts?.shift.set(COMPONENT_NAME, ['KeyP'], () => {
        if (this.posSale.offers.priceList) {
          this.openModalFromShortcut('PriceList');
        }
      });

      this.shortcuts?.pmodShift.set(COMPONENT_NAME, ['KeyH'], () => {
        this.openModalFromShortcut('SavedInvoice');
      });

      this.shortcuts?.pmodShift.set(COMPONENT_NAME, ['Backspace'], async () => {
        if (!this.closeOpenModal()) {
          await this.clearCart();
        }
      });

      this.shortcuts?.pmodShift.set(COMPONENT_NAME, ['KeyP'], () => {
        if (!this.disablePayButton) {
          this.openModalFromShortcut('Payment');
        }
      });

      this.shortcuts?.pmodShift.set(COMPONENT_NAME, ['KeyS'], async () => {
        if (!this.hasAnyOpenModal() && !this.sinvDoc.isSubmitted) {
          await this.holdSale();
        }
      });

      this.shortcuts?.shift.set(COMPONENT_NAME, ['KeyL'], () => {
        if (this.posSale.canRedeemLoyalty) {
          this.openModalFromShortcut('LoyaltyProgram');
        }
      });

      this.shortcuts?.shift.set(COMPONENT_NAME, ['KeyC'], () => {
        if (this.posSale.canApplyCoupon) {
          this.openModalFromShortcut('CouponCode');
        }
      });
    },
    /** Opens a dialog from a shortcut, unless one is open, so dialogs do not stack. */
    openModalFromShortcut(modal: ModalName) {
      if (!this.hasAnyOpenModal()) {
        this.toggleModal(modal, true);
      }
    },
    /** Holds the sale to resume later, once its cart changes are done; whether it held. */
    async holdSale(): Promise<boolean> {
      const sale = this.sinvDoc;
      try {
        if (!(await this.posSale.hold())) {
          this.showValidationToast('saving');
          return false;
        }
      } catch (error) {
        reportPOSError(error);
        return false;
      }

      showToast({
        type: 'success',
        message: t`Sales Invoice ${sale.name as string} is Saved`,
        duration: 'short',
      });
      return true;
    },
    async setItemGroup(itemGroupName: string) {
      this.selectedItemGroup = itemGroupName;
      await this.setItems();
    },
    async setItems() {
      const profile = this.posProfile as POSProfile | null;
      const visibility = getItemVisibility(profile);
      const filters = getPOSItemFilters(visibility, this.selectedItemGroup);
      const items = await getPOSItemRecords(filters);
      const hideUnavailable = !!getPOSSetting(
        profile,
        'hide_unavailable_items'
      );

      this.items = getListedPOSItems(items, this.itemQtyMap, hideUnavailable);
    },
    /** Starts a return of the invoice, once the open sale is left. */
    async startReturn(invoice: string) {
      await this.leaveSale(() =>
        this.posSale.startReturn(invoice).catch(reportPOSError)
      );
    },
    toggleView() {
      this.tableView = !this.tableView;
    },
    closeShift() {
      this.toggleModal('ShiftClose', false);
    },
    async setItemQtyMap() {
      this.itemQtyMap = await getItemQtyMap();
    },
    /** Turning redemption on asks for the points; off clears them. */
    async setLoyalty(on: boolean) {
      if (on) {
        return this.openLoyaltyProgram();
      }

      await this.setLoyaltyPoints(0);
    },
    async setLoyaltyPoints(value: number) {
      await redeemLoyaltyPoints(this.sinvDoc, value).catch(reportPOSError);
    },
    /** Resumes a held sale, once the open sale is left; a submitted one goes on to its payment. */
    async resumeSale({ name }: { name: string }) {
      await this.leaveSale(() => this.openSale(name));
    },
    async openSale(name: string) {
      try {
        await this.posSale.resume(name);
      } catch (error) {
        reportPOSError(error);
        return;
      }

      this.toggleModal('SavedInvoice', false);
      if (this.sinvDoc.isSubmitted) {
        this.toggleModal('Payment');
      }
    },
    async addItem(
      item: POSItem | undefined,
      quantity = 1,
      addition: CartAddition = {}
    ) {
      if (!item) {
        return;
      }

      if (item.hasBatch) {
        // Refused before the cashier picks a batch for it.
        try {
          validateCartAddition(this.sinvDoc as SalesInvoice);
        } catch (error) {
          reportCartError(error);
          return;
        }

        this.selectBatch(item, quantity, addition);
        return;
      }

      await addToCart(
        this.sinvDoc as SalesInvoice,
        item,
        quantity,
        addition
      ).catch(reportCartError);
    },
    selectBatch(item: POSItem, quantity: number, addition: CartAddition) {
      this.selectedItemForBatch = item.name;
      this.pendingBatchItem = { item, quantity, addition };
      this.toggleModal('BatchSelection', true);
    },
    async handleBatchSelected(batchName: string) {
      if (!this.pendingBatchItem) {
        return;
      }

      const { item, quantity, addition } = this.pendingBatchItem as {
        item: POSItem;
        quantity: number;
        addition: CartAddition;
      };
      this.pendingBatchItem = null;

      await addToCart(this.sinvDoc as SalesInvoice, item, quantity, {
        ...addition,
        batch: batchName,
      }).catch(reportCartError);
    },

    /** Submits or pays the sale; once it is done, the rest only warns and the next sale starts. */
    async createTransaction(shouldPrint = false, pay = false) {
      const sale = this.sinvDoc;
      const isPayingSubmitted = sale.isSubmitted;
      const print = () => routeTo(getPrintRoute(sale.schemaName, sale.name!));
      let result: POSCheckoutResult;
      try {
        result = await this.posSale.checkOut(pay, [
          () => this.closePayment(),
          ...(shouldPrint ? [print] : []),
          () => this.refreshItems(),
        ]);
      } catch (error) {
        reportPOSError(error);
        return;
      }

      this.announceCheckout(result, isPayingSubmitted);
    },
    async closePayment() {
      this.closeAllModals();
      await nextTick();
    },
    async refreshItems() {
      await this.setItemQtyMap();
      await this.setItems();
    },
    /** Says the sale is submitted, or paid; its payments are named once the server says which. */
    announceCheckout(
      { invoice, payments }: POSCheckoutResult,
      isPayingSubmitted: boolean
    ) {
      if (!isPayingSubmitted) {
        this.showSaleToast(invoice);
      }

      // The sale is done; a failed lookup only says so.
      payments
        .then((names) =>
          isPayingSubmitted
            ? this.showPaymentToast(names)
            : this.showSaleToast(invoice, names)
        )
        .catch(reportPOSError);
    },
    showPaymentToast(payments: string[]) {
      if (!payments.length) {
        return;
      }

      showToast({
        type: 'success',
        message: t`Payment ${payments.join(', ')} is Saved`,
        duration: 'short',
      });
    },
    /** One toast per sale: the payments, once known, replace the submit message. */
    showSaleToast(invoice: string, payments: string[] = []) {
      showToast({
        id: `pos-sale-${invoice}`,
        type: 'success',
        message: payments.length
          ? t`Sales Invoice ${invoice} submitted with Payment ${payments.join(', ')}`
          : t`Sales Invoice ${invoice} is Submitted`,
        duration: 'short',
      });
    },
    async clearCart() {
      await this.posSale.startSale().catch(reportPOSError);
      await this.setItems();
    },
    toggleModal(modal: ModalName, value?: boolean) {
      if (value !== undefined) {
        return (this[`open${modal}Modal`] = value);
      }

      return (this[`open${modal}Modal`] = !this[`open${modal}Modal`]);
    },
    closeAllModals() {
      for (const modal of modalNames) {
        this[`open${modal}Modal`] = false;
      }
    },
    async routeToSinvList() {
      await this.leaveSale(() => routeTo('/list/SalesInvoice'));
    },
    /** Runs `next` once the sale is left; one with items is first held or discarded, as the cashier picks. */
    async leaveSale(next: () => Promise<unknown>) {
      // An item still being added counts.
      await whenCartSettled(this.sinvDoc);
      if (!this.sinvDoc.items?.length) {
        return await next();
      }

      if (this.sinvDoc.isSubmitted) {
        return await this.confirmLeavingSubmitted(next);
      }

      const title = t`Leave this sale?`;
      const message = t`Save this sale to resume it later, or discard its items and continue.`;
      if (isMobile.value) {
        return await showDialog({
          title,
          detail: message,
          buttons: [
            {
              label: t`Save and continue`,
              action: () => this.saveAndContinue(next),
              isPrimary: true,
            },
            {
              label: t`Discard and continue`,
              action: () => this.discardAndContinue(next),
            },
            { label: t`Cancel`, action: () => null, isEscape: true },
          ],
        });
      }

      dialog.confirm({
        title,
        message,
        actions: [
          { label: t`Cancel`, variant: 'ghost' },
          {
            label: t`Discard and continue`,
            theme: 'red',
            variant: 'subtle',
            onClick: () => this.discardAndContinue(next),
          },
          {
            label: t`Save and continue`,
            variant: 'solid',
            onClick: () => this.saveAndContinue(next),
          },
        ],
      });
    },
    /** A submitted sale has nothing to save, so it can only be left or kept open. */
    async confirmLeavingSubmitted(next: () => Promise<unknown>) {
      return await showDialog({
        title: t`Leave this sale?`,
        detail: t`This invoice is already submitted. Its payment can be taken later.`,
        buttons: [
          {
            label: t`Leave`,
            action: () => this.discardAndContinue(next),
            isPrimary: true,
          },
          { label: t`Cancel`, action: () => null, isEscape: true },
        ],
      });
    },
    /** POS stays cached when left, so the sale is cleared first. */
    async discardAndContinue(next: () => Promise<unknown>) {
      await this.clearCart();
      await next();
    },
    /** Goes on only once the sale is held, so a refused hold keeps it open. */
    async saveAndContinue(next: () => Promise<unknown>) {
      if (await this.holdSale()) {
        await next();
      }
    },
    showValidationToast(method: string) {
      let message = t`Customer has no loyalty points to redeem`;
      if (!this.sinvDoc.items?.length) {
        message = t`Please add items`;
      } else if (!this.sinvDoc.customer) {
        message = t`Please select a customer`;
      }

      showToast({
        id: 'pos-validation',
        type: 'error',
        message: t`${message} before ${method}`,
      });
    },
    openCouponCode() {
      if (!this.posSale.canApplyCoupon) {
        return this.showValidationToast('applying coupon');
      }

      this.toggleModal('CouponCode', true);
    },
    openLoyaltyProgram() {
      if (!this.posSale.canRedeemLoyalty) {
        return this.showValidationToast('applying loyalty points');
      }

      this.toggleModal('LoyaltyProgram', true);
    },
    openMenuAction(modal: ModalName) {
      this.isMenuOpen = false;
      if (modal === 'LoyaltyProgram') {
        return this.openLoyaltyProgram();
      }

      if (modal === 'CouponCode') {
        return this.openCouponCode();
      }

      this.toggleModal(modal, true);
    },

    cancelPayment() {
      (
        this.$refs.payment as InstanceType<typeof PaymentModal>
      ).cancelTransaction();
    },
    handlePaymentAction() {
      if (!this.posSale.isReady) {
        this.showValidationToast('payment');
        return;
      }

      this.toggleModal('Payment', true);
    },
    getAmountToPay,
    routeTo,
  },
});
</script>
