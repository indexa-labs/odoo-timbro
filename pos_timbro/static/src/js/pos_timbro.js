/** @odoo-module **/

import { patch } from "@web/core/utils/patch";
import { _t } from "@web/core/l10n/translation";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import {
    SelectionPopup,
} from "@point_of_sale/app/components/popups/selection_popup/selection_popup";
import {
    TextInputPopup,
} from "@point_of_sale/app/components/popups/text_input_popup/text_input_popup";
import { makeAwaitable } from "@point_of_sale/app/utils/make_awaitable_dialog";
import { ControlButtons } from "@point_of_sale/app/screens/product_screen/control_buttons/control_buttons";
import { PosOrder } from "@point_of_sale/app/models/pos_order";
import {
    OrderReceipt,
} from "@point_of_sale/app/screens/receipt_screen/receipt/order_receipt";
import { generateQRCodeDataUrl } from "@point_of_sale/utils";
import OrderPaymentValidation from "@point_of_sale/app/utils/order_payment_validation";
import { TimbroCheckoutDialog } from "./checkout_dialog";

const DOCUMENTS = [
    { id: "31", label: _t("E31 · Crédito fiscal") },
    { id: "32", label: _t("E32 · Consumo") },
    { id: "45", label: _t("E45 · Gubernamental") },
];

const CHECKOUT_LOCKED_STATES = new Set([
    "reserved",
    "creating",
    "collecting",
    "reconciling",
    "releasing",
    "awaiting_payment",
    "payment_processing",
    "succeeded",
    "applying",
    "applied",
    "cancel_requested",
    "release_pending",
    "action_required",
]);

function checkoutErrorMessage(error) {
    return (
        error?.data?.message ||
        error?.message ||
        _t("No se pudo preparar el pago con Timbro")
    );
}

patch(PosOrder.prototype, {
    setup(vals) {
        super.setup(...arguments);
        this.timbro_document_code =
            vals.timbro_document_code || this.config.timbro_default_document_code || "32";
        this.timbro_fiscal_state = vals.timbro_fiscal_state || false;
        // These names are the persisted Odoo fields. Keep the `timbro_*`
        // properties local to the POS model so the browser never needs the
        // server-only attempt model.
        this.timbro_checkout_attempt_id =
            vals.timbro_checkout_attempt_id || vals.checkout_attempt_id || false;
        this.timbro_checkout_state =
            vals.timbro_checkout_state || vals.checkout_attempt_state || false;
        this.timbro_checkout_payment_status =
            vals.timbro_checkout_payment_status || vals.checkout_payment_status || false;
        this.timbro_checkout_url = vals.timbro_checkout_url || vals.checkout_url || false;
        this.timbro_checkout_locked = Boolean(
            vals.timbro_checkout_locked ?? vals.checkout_locked
        );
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
    applyTimbroCheckoutProjection(projection) {
        this.timbro_checkout_attempt_id = projection.attemptId || false;
        this.timbro_checkout_state = projection.state || false;
        this.timbro_checkout_payment_status = projection.paymentStatus || false;
        this.timbro_checkout_url = projection.checkoutUrl || false;
        this.timbro_checkout_locked = Boolean(projection.isLocked);
        return projection;
    },
    assertEditable() {
        if (
            this.timbro_checkout_locked ||
            CHECKOUT_LOCKED_STATES.has(this.timbro_checkout_state)
        ) {
            throw new Error(_t("Esta cuenta está reservada para un pago con Timbro"));
        }
        return super.assertEditable(...arguments);
    },
    canPay() {
        if (
            this.timbro_checkout_locked ||
            CHECKOUT_LOCKED_STATES.has(this.timbro_checkout_state)
        ) {
            return false;
        }
        return super.canPay(...arguments);
    },
});

patch(ControlButtons.prototype, {
    setup() {
        super.setup(...arguments);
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
    async _timbroCheckoutCall(method, order) {
        const projection = await this.pos.data.call("pos.order", method, [[order.id]]);
        return order.applyTimbroCheckoutProjection(projection);
    },
    async clickTimbroCheckout() {
        let order = this.currentOrder;
        if (!order || order.isEmpty()) {
            this.dialog.add(AlertDialog, {
                title: _t("Cuenta vacía"),
                body: _t("Agrega un producto antes de preparar el pago"),
            });
            return;
        }
        try {
            const syncedOrders = await this.pos.syncAllOrders({
                orders: [order],
                throw: true,
                force: true,
            });
            const syncedOrder = syncedOrders?.find((candidate) => candidate.uuid === order.uuid);
            if (syncedOrder) {
                order = syncedOrder;
            }
            if (typeof order.id !== "number") {
                throw new Error(_t("La cuenta todavía no está guardada en Odoo"));
            }
            await this._timbroCheckoutCall("action_timbro_checkout_reserve", order);
            const projection = await this._timbroCheckoutCall(
                "action_timbro_checkout_process",
                order
            );
            const refresh = () =>
                this._timbroCheckoutCall("action_timbro_checkout_process", order);
            const cancel = () =>
                this._timbroCheckoutCall("action_timbro_checkout_cancel", order);
            const print = () =>
                this.pos.printReceipt({ order, printBillActionTriggered: true });
            if (projection.checkoutUrl) {
                await print();
            }
            this.dialog.add(TimbroCheckoutDialog, {
                initialProjection: projection,
                onCancel: cancel,
                onPrint: print,
                onRefresh: refresh,
            });
        } catch (error) {
            this.dialog.add(AlertDialog, {
                title: _t("Pago con Timbro no disponible"),
                body: checkoutErrorMessage(error),
            });
        }
    },
});

patch(OrderReceipt.prototype, {
    get timbroCheckoutQrCode() {
        return this.order.timbro_checkout_url
            ? generateQRCodeDataUrl(this.order.timbro_checkout_url)
            : "";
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
