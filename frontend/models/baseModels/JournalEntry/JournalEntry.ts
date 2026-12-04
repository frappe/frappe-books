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
      'number_series',
      'entry_type',
      'posting_date',
      'accounts',
      'reference_number',
      'reference_date',
      'user_remark',
      'attachment',
      'status',
    ],
  };
  static override previewMethod = 'preview';
  static override rowModels = { accounts: JournalEntryAccount };

  get isTransactional() {
    return true;
  }

  static filters: FiltersMap = {
    number_series: () => [['reference_type', '=', 'JournalEntry']],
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
        'entry_type',
        'reference_number',
      ],
    };
  }
}
