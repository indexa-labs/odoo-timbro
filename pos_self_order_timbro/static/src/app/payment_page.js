import { onWillUnmount } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { rpc } from "@web/core/network/rpc";
import { patch } from "@web/core/utils/patch";
import { generateQRCodeDataUrl } from "@point_of_sale/utils";
import { PaymentPage } from "@pos_self_order/app/pages/payment_page/payment_page";
import { POLL_DELAY_MS, PROVIDER, sleep } from "@pos_timbro/app/payment_timbro_checkout";

const STILL_CHECKING = _t("We are still checking your payment. Try again in a moment.");

/**
 * Timbro Checkout at the kiosk: the server creates the QR's payment from the order it priced and records the sale
 * once Checkout confirms it, from Checkout's webhook or from the page's own checks.
 */
patch(PaymentPage.prototype, {
    setup() {
        super.setup(...arguments);
        onWillUnmount(() => {
            this.timbroLeft = true;
            this.timbroWatch = null;
        });
    },

    get isTimbroCheckout() {
        return this.selectedPaymentMethod?.payment_provider === PROVIDER;
    },

    timbroRequest(route, params = {}) {
        const order = this.timbroOrder;
        return rpc(`/pos-self-order/timbro/${route}`, {
            access_token: this.selfOrder.access_token,
            order_id: order.id,
            order_access_token: order.access_token,
            ...params,
        });
    },

    async startPayment() {
        if (!this.isTimbroCheckout) {
            return super.startPayment(...arguments);
        }
        this.state.qrCode = null;
        this.state.paymentCancelled = false;
        this.selfOrder.paymentError = false;
        this.timbroOrder = await this.selfOrder.sendDraftOrderToServer();
        if (!this.timbroOrder) {
            // The kiosk already showed why the server refused the order.
            this.selfOrder.paymentError = true;
            return;
        }
        try {
            const result = await this.timbroRequest("payment", { payment_method_id: this.selectedPaymentMethod.id });
            if (result.paid) {
                return this.showTimbroPaid(result.order);
            }
            this.state.qrCode = generateQRCodeDataUrl(result.url);
            this.watchTimbroPayment();
        } catch (error) {
            this.selfOrder.handleErrorNotification(error);
            this.selfOrder.paymentError = true;
        }
    },

    async watchTimbroPayment() {
        const watch = (this.timbroWatch = {});
        let declinedAt = -Infinity;
        while (this.timbroWatch === watch) {
            await sleep(POLL_DELAY_MS);
            let result;
            try {
                result = this.timbroWatch === watch && (await this.timbroRequest("payment-status"));
            } catch {
                // A missed check is retried; the QR stays payable.
                continue;
            }
            if (this.timbroWatch !== watch) {
                return;
            }
            if (result.paid) {
                return this.showTimbroPaid(result.order);
            }
            // The customer may try again on the same QR until it expires, so a new decline only shows its reason.
            const decline = result.status === "requires_customer_action" && result.lastDecline;
            if (decline && Date.parse(decline.attemptedAt) > declinedAt) {
                declinedAt = Date.parse(decline.attemptedAt);
                this.selfOrder.notification.add(decline.message, { type: "warning" });
            }
            if (result.status === "canceled" || result.status === "expired") {
                this.timbroWatch = null;
                this.state.qrCode = null;
                this.selfOrder.paymentError = true;
                this.selfOrder.notification.add(
                    result.status === "expired"
                        ? _t("The QR code expired. Try again or choose another way to pay.")
                        : _t("The payment was canceled. Try again or choose another way to pay."),
                    { type: "warning" }
                );
            }
        }
    },

    async back() {
        if (this.isTimbroCheckout && this.state.qrCode) {
            // Leaving cancels the QR, unless the customer already paid it.
            this.timbroWatch = null;
            let result;
            try {
                result = await this.timbroRequest("cancel");
            } catch (error) {
                this.selfOrder.handleErrorNotification(error);
                this.watchTimbroPayment();
                return;
            }
            if (result.paid) {
                return this.showTimbroPaid(result.order);
            }
            if (!result.closed) {
                this.selfOrder.notification.add(STILL_CHECKING, { type: "warning" });
                this.watchTimbroPayment();
                return;
            }
        }
        return super.back(...arguments);
    },

    /** Open the confirmation page of the order the server just paid, unless the bus already opened it. */
    showTimbroPaid(data) {
        this.timbroWatch = null;
        if (this.timbroLeft) {
            return;
        }
        this.selfOrder.models.connectNewData(data);
        this.selfOrder.confirmationPage(
            "order",
            this.selfOrder.config.self_ordering_mode,
            data["pos.order"][0].access_token
        );
    },
});
