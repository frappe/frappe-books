<template>
  <Modal
    :open-modal="modalStatus"
    :title="fieldLabel"
    :subtitle="selectedItemRow?.item ?? ''"
    @closemodal="closeKeyboardModal"
  >
    <NumericKeypad
      ref="keypad"
      v-model="selectedValue"
      :label="fieldLabel"
      :error="validationError"
      :disabled="saving"
      @submit="saveSelectedItem"
      @cancel="closeKeyboardModal"
    />

    <template #actions>
      <FrappeButton
        size="lg"
        class="flex-1"
        :disabled="saving"
        @click="closeKeyboardModal"
        >{{ t`Cancel` }}</FrappeButton
      >
      <FrappeButton
        size="lg"
        class="flex-1"
        variant="solid"
        :disabled="saving"
        :loading="saving"
        @click="saveSelectedItem"
        >{{ t`Save` }}</FrappeButton
      >
    </template>
  </Modal>
</template>

<script lang="ts">
import { Button as FrappeButton } from 'frappe-ui';
import { SalesInvoiceItem } from 'models/invoices/InvoiceItem';
import Modal from 'src/components/POS/POSDialog.vue';
import NumericKeypad from 'src/components/POS/NumericKeypad.vue';
import {
  getPOSRowFieldLabel,
  POSRowField,
  setPOSRowDraft,
} from 'src/utils/posCart';
import { defineComponent } from 'vue';

type NumericKeypadRef = {
  begin: () => Promise<void>;
  focusInput: () => void;
};

export default defineComponent({
  name: 'KeyboardModal',
  components: { FrappeButton, Modal, NumericKeypad },
  props: {
    modalStatus: Boolean,
    selectedItemRow: { type: SalesInvoiceItem, required: true },
    selectedItemField: { type: String, default: '' },
  },
  emits: ['toggleModal'],
  data() {
    return {
      selectedValue: '',
      validationError: '',
      saving: false,
    };
  },
  computed: {
    fieldLabel(): string {
      return (
        getPOSRowFieldLabel(
          this.selectedItemRow,
          this.selectedItemField as POSRowField
        ) || this.t`Value`
      );
    },
    keypad(): NumericKeypadRef | undefined {
      return this.$refs.keypad as NumericKeypadRef | undefined;
    },
  },
  watch: {
    async modalStatus(isOpen) {
      if (!isOpen) {
        return;
      }

      this.loadSelectedValue();
      await this.$nextTick();
      await this.keypad?.begin();
    },
  },
  async mounted() {
    if (!this.modalStatus) {
      return;
    }

    this.loadSelectedValue();
    await this.$nextTick();
    await this.keypad?.begin();
  },
  methods: {
    async saveSelectedItem() {
      if (this.saving) {
        return;
      }

      this.saving = true;
      try {
        this.validationError = await setPOSRowDraft(
          this.selectedItemRow,
          this.selectedItemField as POSRowField,
          this.selectedValue
        );
      } finally {
        this.saving = false;
      }

      if (this.validationError) {
        this.keypad?.focusInput();
        return;
      }

      this.$emit('toggleModal', 'Keyboard');
    },
    loadSelectedValue() {
      const value = this.selectedItemRow?.[this.selectedItemField];
      this.selectedValue = value?.toString() ?? '';
      this.validationError = '';
      this.saving = false;
    },
    closeKeyboardModal() {
      this.validationError = '';
      this.$emit('toggleModal', 'Keyboard');
    },
  },
});
</script>
