import { ListViewSettings } from 'fyo/model/types';
import { FrappeDoc } from 'src/frappe/document';

/** Books Item Enquiry, served by Frappe. POS records enquiries; the list only shows them. The server gives an enquiry its customer's mobile number as contact. */
export class ItemEnquiry extends FrappeDoc {
  static override doctype = 'Books Item Enquiry';
  static override presentation = {
    label: 'Item Enquiry',
    nameField: { label: 'ID' },
    create: false,
  };
  static override previewMethod = 'preview';

  static override getListViewSettings(): ListViewSettings {
    return {
      columns: [
        'item',
        'customer',
        'contact',
        'description',
        'similar_product',
      ],
    };
  }
}
