import { _t } from "@web/core/l10n/translation";
import { PaymentInterface } from "@point_of_sale/app/utils/payment/payment_interface";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { generateQRCodeDataUrl } from "@point_of_sale/utils";
import { registry } from "@web/core/registry";

const POLL_DELAY_MS = 2000;
// A declined card rests while the payer may try another one, so only these end a payment.
const FINAL_STATUSES = new Set(["succeeded", "canceled", "expired"]);

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export class PaymentTimbroCheckout extends PaymentInterface {
    setup() {
        super.setup(...arguments);
        this.supports_refunds = false;
    }

    async sendPaymentRequest(line) {
        await super.sendPaymentRequest(...arguments);
        if (line.amount <= 0) {
            this._showError(_t("Timbro Checkout solo cobra montos positivos."));
            return false;
        }
        line.setPaymentStatus("waitingCard");
        // Each send is its own Checkout payment, so Retry starts a new one after a canceled or expired send.
        line.timbro_checkout_attempt = (line.timbro_checkout_attempt || 0) + 1;
        const order = line.pos_order_id;
        // The line's share of the order's ITBIS; Checkout needs the tax inside an amount-only payment.
        const taxIncluded = order.priceIncl ? (order.amountTaxes * line.amount) / order.priceIncl : 0;
        let payment;
        try {
            payment = await this._call(
                "timbro_checkout_create",
                line.uuid,
                line.timbro_checkout_attempt,
                line.amount,
                taxIncluded
            );
        } catch (error) {
            this._showError(error?.data?.message || error?.message || _t("No se pudo cobrar con Checkout."));
            return false;
        }
        line.transaction_id = payment.id;
        line.qr_code = generateQRCodeDataUrl(payment.url);
        this.pos.displayQrCode(line);
        try {
            const status = await this._finalStatus(line);
            if (status !== "succeeded") {
                this.notification.add(_t("El cobro con Checkout terminó sin pago (%s).", status), {
                    type: "warning",
                });
            }
            return status === "succeeded";
        } finally {
            this.pos.closeQrCode();
            line.qr_code = false;
        }
    }

    async sendPaymentCancel(line) {
        await super.sendPaymentCancel(...arguments);
        if (!line.transaction_id) {
            return true;
        }
        try {
            await this._call("timbro_checkout_cancel", line.transaction_id);
        } catch (error) {
            this._showError(error?.data?.message || error?.message || _t("Checkout no aceptó la cancelación."));
            return false;
        }
        // Cancelling only asks Checkout; the payer may still finish first, so wait for the outcome.
        const status = await this._finalStatus(line);
        if (status === "succeeded") {
            this._showError(_t("El cliente ya pagó este cobro; no se canceló."));
            return false;
        }
        return true;
    }

    async _finalStatus(line) {
        // Poll until Checkout reports a final status. Stopping earlier could leave a payment the
        // payer completes after the register moved on.
        for (;;) {
            try {
                const payment = await this._call("timbro_checkout_status", line.transaction_id);
                if (FINAL_STATUSES.has(payment.status)) {
                    return payment.status;
                }
            } catch {
                this.notification.add(_t("Sin respuesta de Checkout; seguimos revisando el cobro."), {
                    type: "warning",
                });
            }
            await sleep(POLL_DELAY_MS);
        }
    }

    _call(method, ...args) {
        return this.callPaymentMethod(method, [[this.payment_method_id.id], ...args]);
    }

    _showError(message) {
        this.dialog.add(AlertDialog, { title: _t("Timbro Checkout"), body: message });
    }
}

registry.category("pos_payment_providers").add("timbro_checkout", PaymentTimbroCheckout);
