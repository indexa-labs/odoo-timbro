import { _t } from "@web/core/l10n/translation";
import { PaymentInterface } from "@point_of_sale/app/utils/payment/payment_interface";
import { PosPayment } from "@point_of_sale/app/models/pos_payment";
import { PosPaymentMethod } from "@point_of_sale/app/models/pos_payment_method";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { generateQRCodeDataUrl } from "@point_of_sale/utils";
import { registry } from "@web/core/registry";
import { patch } from "@web/core/utils/patch";

const PROVIDER = "timbro";
const POLL_DELAY_MS = 2000;
// A declined attempt returns the payment to `requires_customer_action`, so only these end a payment.
const FINAL_STATUSES = new Set(["succeeded", "canceled", "expired"]);
// Checkout keeps a refund in these statuses and never submits it again: it succeeded, or Timbro reviews it.
const ACCEPTED_REFUND_STATUSES = new Set(["succeeded", "operator_required"]);

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function statusOf(paymentMethod, paymentId) {
    return paymentMethod.payment_interface.callPaymentMethod("get_timbro_payment", [
        [paymentMethod.id],
        paymentId,
    ]);
}

function refundOf(paymentMethod, refundId) {
    return paymentMethod.payment_interface.callPaymentMethod("get_timbro_refund", [
        [paymentMethod.id],
        refundId,
    ]);
}

function isCheckoutRefund(line) {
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

patch(PosStore.prototype, {
    async setup() {
        await super.setup(...arguments);
        // Checkout's webhook nudges the register at once; polling covers servers it cannot reach.
        this.data.connectWebSocket("TIMBRO_CHECKOUT_PAYMENT", ({ id }) => {
            const line = this.pendingTimbroCheckoutLines().find((pending) => pending.transaction_id === id);
            if (line) {
                this.settleTimbroCheckoutLine(line);
            }
        });
        // Lines restored after a reload resume waiting for their Checkout payment or refund.
        this.watchTimbroCheckout();
        for (const line of this.models["pos.payment"].filter(
            (line) =>
                isCheckoutRefund(line) &&
                line.transaction_id &&
                line.payment_status === "waiting" &&
                !line.pos_order_id?.finalized
        )) {
            this.waitForTimbroRefund(line).then(async (accepted) => {
                line.handlePaymentResponse(accepted);
                if (accepted && line.pos_order_id === this.getOrder()) {
                    await this.autoValidateOrder({ order: line.pos_order_id });
                }
            });
        }
    },

    pendingTimbroCheckoutLines() {
        return this.models["pos.payment"].filter(
            (line) =>
                line.payment_method_id?.payment_provider === PROVIDER &&
                line.amount > 0 &&
                line.transaction_id &&
                line.payment_status === "waitingScan" &&
                !line.pos_order_id?.finalized
        );
    },

    watchTimbroCheckout() {
        if (this.timbroCheckoutWatch) {
            return;
        }
        this.timbroCheckoutWatch = (async () => {
            try {
                // A line enters `waitingScan` only after its send returns, so check after the first wait.
                do {
                    await sleep(POLL_DELAY_MS);
                    for (const line of this.pendingTimbroCheckoutLines()) {
                        await this.settleTimbroCheckoutLine(line);
                    }
                } while (this.pendingTimbroCheckoutLines().length);
            } finally {
                this.timbroCheckoutWatch = null;
            }
        })();
    },

    async settleTimbroCheckoutLine(line) {
        let payment;
        try {
            payment = await statusOf(line.payment_method_id, line.transaction_id);
        } catch {
            // A missed check is retried; the payment stays open at Checkout.
            return;
        }
        if (line.payment_status !== "waitingScan") {
            return;
        }
        const order = line.pos_order_id;
        // The payer may retry on the same QR until the payment ends, so a new decline is shown and nothing else changes.
        const declinedAt = Date.parse(payment.status === "requires_customer_action" ? payment.lastDecline?.attemptedAt : "");
        if (declinedAt > (line.timbro_checkout_decline_at ?? -Infinity)) {
            line.timbro_checkout_decline_at = declinedAt;
            this.notification.add(payment.lastDecline.message, { type: "warning" });
        }
        if (!FINAL_STATUSES.has(payment.status)) {
            return;
        }
        if (line.uuid === this.qrCode?.paymentline.uuid) {
            this.closeQrCode();
        }
        line.qr_code = false;
        if (payment.status !== "succeeded") {
            line.transaction_id = false;
            line.setPaymentStatus("retry");
            this.notification.add(
                payment.status === "expired" ? _t("The Checkout payment expired.") : _t("The Checkout payment was canceled."),
                { type: "warning" }
            );
            return;
        }
        line.setPaymentStatus("done");
        if (order !== this.getOrder()) {
            this.notification.add(_t("Order %s was paid with Checkout.", order.floatingOrderName), {
                type: "success",
            });
            return;
        }
        await this.autoValidateOrder({ order });
    },

    /**
     * Wait until Checkout keeps or declines `line`'s refund; resolve whether the return may be recorded.
     *
     * A refund Timbro reviews is kept, so the register records it and tells the cashier not to pay it again.
     */
    async waitForTimbroRefund(line) {
        for (;;) {
            let refund;
            try {
                refund = await refundOf(line.payment_method_id, line.transaction_id);
            } catch {
                // A missed check is retried; Checkout keeps working on the refund.
                await sleep(POLL_DELAY_MS);
                continue;
            }
            if (refund.status === "operator_required") {
                this.dialog.add(AlertDialog, {
                    title: _t("Timbro Checkout"),
                    body: _t(
                        "Timbro will review this refund. Your customer gets the money once Timbro approves it, so do not refund them another way."
                    ),
                });
            }
            if (ACCEPTED_REFUND_STATUSES.has(refund.status)) {
                return true;
            }
            if (refund.status === "declined") {
                this.dialog.add(AlertDialog, {
                    title: _t("Timbro Checkout"),
                    body: _t(
                        "%s To refund your customer another way or to try again, remove this payment.",
                        refund.decline || _t("Checkout did not approve the refund.")
                    ),
                });
                return false;
            }
            await sleep(POLL_DELAY_MS);
        }
    },

    /** Free `line` only when Checkout declined its refund; Checkout keeps any other refund. */
    async releaseTimbroRefund(line) {
        let refund;
        try {
            refund = await refundOf(line.payment_method_id, line.transaction_id);
        } catch {
            refund = null;
        }
        if (refund?.status === "declined") {
            return true;
        }
        this.dialog.add(AlertDialog, {
            title: _t("Timbro Checkout"),
            body: _t("Checkout already has this refund, so it cannot be canceled. Wait for Checkout's answer."),
        });
        return false;
    },
});

patch(PaymentScreen.prototype, {
    async sendForceDone(line) {
        if (line.payment_method_id?.payment_provider !== PROVIDER) {
            return super.sendForceDone(...arguments);
        }
        if (isCheckoutRefund(line)) {
            const refund = line.transaction_id && (await refundOf(line.payment_method_id, line.transaction_id));
            if (ACCEPTED_REFUND_STATUSES.has(refund?.status)) {
                return super.sendForceDone(...arguments);
            }
            this.notification.add(_t("Checkout has not confirmed this refund yet."), { type: "warning" });
            return;
        }
        // Only Checkout can say a payment succeeded; ask it now instead of marking the line paid.
        await this.pos.settleTimbroCheckoutLine(line);
        if (line.payment_status === "waitingScan") {
            this.notification.add(_t("Checkout has not confirmed this payment yet."), { type: "warning" });
        }
    },

    async sendForceCancel(line) {
        if (isCheckoutRefund(line) && line.transaction_id && !(await this.pos.releaseTimbroRefund(line))) {
            return;
        }
        return super.sendForceCancel(...arguments);
    },
});
