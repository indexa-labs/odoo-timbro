import { _t } from "@web/core/l10n/translation";
import { PaymentInterface } from "@point_of_sale/app/utils/payment/payment_interface";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { generateQRCodeDataUrl } from "@point_of_sale/utils";
import { registry } from "@web/core/registry";

const POLL_DELAY_MS = 2000;
const FINAL_STATUSES = new Set(["succeeded", "declined", "canceled", "expired"]);

export class PaymentTimbroCheckout extends PaymentInterface {
    async sendPaymentRequest(line) {
        await super.sendPaymentRequest(...arguments);
        if (line.amount <= 0) {
            this._showError(_t("Timbro Checkout solo cobra montos positivos."));
            return false;
        }
        line.setPaymentStatus("waitingCard");
        try {
            const order = line.pos_order_id;
            // The line's share of the order's ITBIS; Checkout needs the tax inside an amount-only payment.
            const taxIncluded = order.priceIncl ? (order.amountTaxes * line.amount) / order.priceIncl : 0;
            const payment = await this._call("timbro_checkout_create", line.uuid, line.amount, taxIncluded);
            line.transaction_id = payment.id;
            if (payment.url) {
                line.qr_code = generateQRCodeDataUrl(payment.url);
                this.pos.displayQrCode(line);
            }
            const status = await this._finalStatus(line);
            if (status === "succeeded") {
                return true;
            }
            this._showError(
                _t("El cobro terminó como «%s». Elimina la línea y cobra otra vez.", status)
            );
            return false;
        } catch (error) {
            this._showError(error?.data?.message || error?.message || _t("No se pudo cobrar con Checkout."));
            return false;
        } finally {
            this.pos.closeQrCode();
            line.qr_code = false;
        }
    }

    async sendPaymentCancel(line) {
        await super.sendPaymentCancel(...arguments);
        if (line.transaction_id) {
            await this._call("timbro_checkout_cancel", line.transaction_id);
        }
        return true;
    }

    async _finalStatus(line) {
        // The cashier cancelling moves the line out of `waitingCard`, which ends the wait.
        while (line.payment_status === "waitingCard") {
            const payment = await this._call("timbro_checkout_status", line.transaction_id);
            if (FINAL_STATUSES.has(payment.status)) {
                return payment.status;
            }
            await new Promise((resolve) => setTimeout(resolve, POLL_DELAY_MS));
        }
        return "canceled";
    }

    _call(method, ...args) {
        return this.callPaymentMethod(method, [[this.payment_method_id.id], ...args]);
    }

    _showError(message) {
        this.dialog.add(AlertDialog, { title: _t("Timbro Checkout"), body: message });
    }
}

registry.category("pos_payment_providers").add("timbro_checkout", PaymentTimbroCheckout);
