import { patch } from "@web/core/utils/patch";
import { SplitBillScreen } from "@pos_restaurant/app/screens/split_bill_screen/split_bill_screen";

patch(SplitBillScreen.prototype, {
    // The last hook core calls with both orders before it syncs the split.
    async handleServiceFeeLines(originalOrder, newOrder) {
        await super.handleServiceFeeLines(...arguments);
        if (originalOrder.l10n_do_pos_fiscal_family !== "e") {
            return;
        }
        newOrder.update({
            partner_id: originalOrder.partner_id,
            to_invoice: originalOrder.to_invoice,
            l10n_do_document_code: originalOrder.l10n_do_document_code,
            l10n_do_government_entity_kind: originalOrder.l10n_do_government_entity_kind,
            l10n_do_government_authority_reference:
                originalOrder.l10n_do_government_authority_reference,
            l10n_do_special_regime_basis_kind: originalOrder.l10n_do_special_regime_basis_kind,
            l10n_do_special_regime_authority_reference:
                originalOrder.l10n_do_special_regime_authority_reference,
            l10n_do_exporter_kind: originalOrder.l10n_do_exporter_kind,
            l10n_do_export_authority_reference: originalOrder.l10n_do_export_authority_reference,
        });
    },
});
