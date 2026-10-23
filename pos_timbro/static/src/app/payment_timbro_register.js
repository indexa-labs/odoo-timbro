import { _t } from "@web/core/l10n/translation";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { AlertDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { patch } from "@web/core/utils/patch";
import {
    FINAL_STATUSES,
    POLL_DELAY_MS,
    PROVIDER,
    isCheckoutRefund,
    sleep,
    statusOf,
} from "@pos_timbro/app/payment_timbro_checkout";

// Checkout keeps a refund in these statuses and never submits it again: it succeeded, or Timbro reviews it.
const ACCEPTED_REFUND_STATUSES = new Set(["succeeded", "operator_required"]);

function refundOf(paymentMethod, refundId) {
    return paymentMethod.payment_interface.callPaymentMethod("get_timbro_refund", [
        [paymentMethod.id],
        refundId,
    ]);
}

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
