import { Fyo } from 'fyo';
import { Action, FiltersMap, ListViewSettings } from 'fyo/model/types';
import { getDocStatusListColumn, getLedgerLinkAction } from 'models/helpers';
import { FrappeDoc } from 'src/frappe/document';
import { JournalEntryAccount } from '../JournalEntryAccount/JournalEntryAccount';

/**
 * Books Journal Entry, served by Frappe. Its controller fills the number
 * series and the amount that balances the entry, and checks that debits
 * equal credits.
 */
export class JournalEntry extends FrappeDoc {
  static override doctype = 'Books Journal Entry';
  static override presentation = {
    label: 'Journal Entry',
    nameField: { label: 'Entry No' },
    fileFields: [
      'name',
      'naming_series',
      'voucher_type',
      'posting_date',
      'accounts',
      'cheque_no',
      'cheque_date',
      'user_remark',
    ],
  };
  static override previewMethod = 'preview';
  static override rowModels = { accounts: JournalEntryAccount };

  get isTransactional() {
    return true;
  }

  static filters: FiltersMap = {
    naming_series: () => [['reference_type', '=', 'JournalEntry']],
  };

  static getActions(fyo: Fyo): Action[] {
    return [getLedgerLinkAction(fyo)];
  }

  static getListViewSettings(): ListViewSettings {
    return {
      columns: [
        'name',
        getDocStatusListColumn(),
        'posting_date',
        'voucher_type',
        'cheque_no',
      ],
    };
  }
}
