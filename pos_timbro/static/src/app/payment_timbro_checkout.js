import { _t } from "@web/core/l10n/translation";
import { PaymentInterface } from "@point_of_sale/app/utils/payment/payment_interface";
import { PosPayment } from "@point_of_sale/app/models/pos_payment";
import { PosPaymentMethod } from "@point_of_sale/app/models/pos_payment_method";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { generateQRCodeDataUrl } from "@point_of_sale/utils";
import { registry } from "@web/core/registry";
import { patch } from "@web/core/utils/patch";

// The self-order kiosk loads this file too, so it imports only what the kiosk's bundle has; the register's
// store and payment screen are in payment_timbro_register.js.

export const PROVIDER = "timbro";
export const POLL_DELAY_MS = 2000;
// A declined attempt returns the payment to `requires_customer_action`, so only these end a payment.
export const FINAL_STATUSES = new Set(["succeeded", "canceled", "expired"]);

export const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

export function statusOf(paymentMethod, paymentId) {
    return paymentMethod.payment_interface.callPaymentMethod("get_timbro_payment", [
        [paymentMethod.id],
        paymentId,
    ]);
}

export function isCheckoutRefund(line) {
    return line.payment_method_id?.payment_provider === PROVIDER && line.amount < 0;
}

/** The Checkout payment of the sale that `line`'s return reverses, when it can cover the refund. */
function refundedCheckoutPayment(line) {
    const refundedOrder = line.pos_order_id.lines.find((orderLine) => orderLine.refunded_orderline_id)
        ?.refunded_orderline_id.order_id;
    return refundedOrder?.payment_ids.find(
        (payment) =>
            payment.payment_method_id?.payment_provider === PROVIDER &&
            payment.transaction_id &&
            payment.amount >= -line.amount
    );
}

/**
 * Timbro Checkout as a Quick Pay (QR code) method: Send shows the payment's QR on the register and
 * the customer display, and the store settles the line when Checkout reports the outcome. On a return
 * of a sale paid with Checkout, Send refunds that payment.
 */
export class PaymentTimbroCheckout extends PaymentInterface {
    async sendPaymentRequest(line) {
        if (line.amount < 0) {
            return this.sendRefundRequest(line);
        }
        if (!line.transaction_id || !line.qr_code) {
            const order = line.pos_order_id;
            // The line's share of the order's ITBIS; Checkout needs the tax inside an amount-only payment.
            const taxIncluded = order.priceIncl ? (order.amountTaxes * line.amount) / order.priceIncl : 0;
            // Each send is its own Checkout payment, so a send after a canceled or expired one starts fresh.
            const payment = await this.callPaymentMethod("create_timbro_payment", [
                [this.payment_method_id.id],
                order.session_id.id,
                line.uuid,
                Date.now(),
                line.amount,
                taxIncluded,
            ]);
            line.transaction_id = payment.id;
            line.qr_code = generateQRCodeDataUrl(payment.url);
        }
        this.pos.displayQrCode(line);
        this.pos.watchTimbroCheckout();
        return true;
    }

    async sendRefundRequest(line) {
        if (!line.transaction_id) {
            let refund;
            try {
                // The server refunds only a line of a return it holds, so the draft return goes first.
                await this.pos.syncAllOrders({ orders: [line.pos_order_id], force: true, throw: true });
                // The line refunds once: sending it again returns the same refund.
                refund = await this.callPaymentMethod("create_timbro_refund", [
                    [this.payment_method_id.id],
                    line.pos_order_id.uuid,
                    line.uuid,
                ]);
            } catch (error) {
                this._showError(
                    _t(
                        "%s Click Refund again to find out whether it went through before you refund your customer another way.",
                        error?.data?.message || error?.message || _t("Checkout did not answer.")
                    )
                );
                return false;
            }
            line.transaction_id = refund.id;
        }
        return this.pos.waitForTimbroRefund(line);
    }

    async sendPaymentCancel(line) {
        if (!line.transaction_id) {
            return true;
        }
        if (isCheckoutRefund(line)) {
            return this.pos.releaseTimbroRefund(line);
        }
        try {
            await this.callPaymentMethod("cancel_timbro_payment", [[this.payment_method_id.id], line.transaction_id]);
        } catch (error) {
            this._showError(error?.data?.message || error?.message || _t("Checkout did not accept the cancellation."));
            return false;
        }
        // Cancelling only asks Checkout; the payer may still finish first, so wait for the outcome.
        for (;;) {
            try {
                const payment = await statusOf(this.payment_method_id, line.transaction_id);
                if (payment.status === "succeeded") {
                    this._showError(_t("The customer already paid, so the payment was not canceled."));
                    return false;
                }
                if (FINAL_STATUSES.has(payment.status)) {
                    line.transaction_id = false;
                    line.qr_code = false;
                    return true;
                }
            } catch {
                // Keep waiting: the cancel already reached Checkout.
            }
            await sleep(POLL_DELAY_MS);
        }
    }

    _showError(message) {
        this.dialog.add(AlertDialog, { title: _t("Timbro Checkout"), body: message });
    }
}

registry.category("pos_payment_providers").add(PROVIDER, PaymentTimbroCheckout);

patch(PosPayment.prototype, {
    handlePaymentResponse(isPaymentSuccessful) {
        if (this.payment_method_id?.payment_provider !== PROVIDER || isCheckoutRefund(this)) {
            return super.handlePaymentResponse(...arguments);
        }
        // Sending only shows the QR; the store settles the line when Checkout reports the outcome.
        this.setPaymentStatus(isPaymentSuccessful ? "waitingScan" : "retry");
        return false;
    },

    handlePaymentCancelResponse(isCancelSuccessful) {
        if (isCheckoutRefund(this) && !isCancelSuccessful) {
            // The refund stays with Checkout, so the line keeps waiting for its answer.
            this.setPaymentStatus("waiting");
            return false;
        }
        return super.handlePaymentCancelResponse(...arguments);
    },
});

patch(PosPaymentMethod.prototype, {
    _checkOrder({ paymentline }) {
        if (this.payment_provider !== PROVIDER) {
            return super._checkOrder(...arguments);
        }
        if (paymentline && paymentline.getAmount() === 0) {
            return { status: false, message: _t("Timbro Checkout cannot collect an amount of zero.") };
        }
        if (paymentline && paymentline.getAmount() < 0 && !refundedCheckoutPayment(paymentline)) {
            return {
                status: false,
                message: _t("Only the return of a sale paid with Timbro Checkout can be refunded with Checkout."),
            };
        }
        // Each Checkout payment has its own QR, so several orders can wait for payment at once.
        return { status: true, message: "" };
    },
});
