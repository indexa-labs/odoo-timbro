/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { SelectionPopup } from "@point_of_sale/app/components/popups/selection_popup/selection_popup";
import { TextInputPopup } from "@point_of_sale/app/components/popups/text_input_popup/text_input_popup";
import { makeAwaitable } from "@point_of_sale/app/utils/make_awaitable_dialog";
import { useService } from "@web/core/utils/hooks";
import { ControlButtons } from "@point_of_sale/app/screens/product_screen/control_buttons/control_buttons";
import { PosOrder } from "@point_of_sale/app/models/pos_order";
import OrderPaymentValidation from "@point_of_sale/app/utils/order_payment_validation";

const DOCUMENTS = [
    { id: "31", label: _t("E31 · Crédito fiscal") },
    { id: "32", label: _t("E32 · Consumo") },
    { id: "45", label: _t("E45 · Gubernamental") },
];

patch(PosOrder.prototype, {
    setup(vals) {
        super.setup(...arguments);
        this.timbro_document_code = vals.timbro_document_code || this.config.timbro_default_document_code || "32";
        this.timbro_fiscal_state = vals.timbro_fiscal_state || false;
        const anonymousPartnerId = this.config.timbro_anonymous_partner_id?.id || this.config.timbro_anonymous_partner_id;
        if (this.config.timbro_enabled && !this.partner_id && anonymousPartnerId) {
            this.partner_id = this.models["res.partner"].get(anonymousPartnerId);
        }
    },
    setTimbroDocumentCode(code) {
        this.assertEditable();
        this.timbro_document_code = code;
        this.setToInvoice(true);
    },
});

patch(ControlButtons.prototype, {
    setup() {
        super.setup(...arguments);
        this.dialog = useService("dialog");
    },
    async clickTimbroDocument() {
        const order = this.currentOrder;
        const selected = await makeAwaitable(this.dialog, SelectionPopup, {
            title: _t("Tipo de comprobante fiscal"),
            list: DOCUMENTS.map((item) => ({
                id: item.id,
                label: item.label,
                isSelected: item.id === order.timbro_document_code,
                item: item.id,
            })),
        });
        if (selected) {
            order.setTimbroDocumentCode(selected);
            if (selected === "45") {
                const authorityReference = await makeAwaitable(this.dialog, TextInputPopup, {
                    title: _t("Referencia de autoridad gubernamental"),
                    placeholder: _t("Referencia requerida para E45"),
                    startingValue: order.timbro_government_authority_reference || "",
                });
                if (authorityReference) {
                    order.timbro_government_authority_reference = authorityReference;
                    order.timbro_government_entity_kind = "central_government";
                }
            }
        }
    },
});

patch(OrderPaymentValidation.prototype, {
    shouldDownloadInvoice() {
        if (this.pos.config.timbro_enabled) {
            return false;
        }
        return super.shouldDownloadInvoice(...arguments);
    },
    async isOrderValid(isForceValidate) {
        if (this.pos.config.timbro_enabled && !this.order.timbro_document_code) {
            this.pos.dialog.add(AlertDialog, {
                title: _t("Falta el tipo fiscal"),
                body: _t("Selecciona el tipo de comprobante antes de cobrar."),
            });
            return false;
        }
        return super.isOrderValid(...arguments);
    },
});
