import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import * as Dialog from "@point_of_sale/../tests/generic_helpers/dialog_util";
import * as FeedbackScreen from "@point_of_sale/../tests/pos/tours/utils/feedback_screen_util";
import * as PaymentScreen from "@point_of_sale/../tests/pos/tours/utils/payment_screen_util";
import * as ProductScreen from "@point_of_sale/../tests/pos/tours/utils/product_screen_util";
import * as TicketScreen from "@point_of_sale/../tests/pos/tours/utils/ticket_screen_util";
import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("pos_timbro_checkout_payment", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPayButton(),
            PaymentScreen.clickPaymentMethod("Timbro Checkout"),
            PaymentScreen.clickSendButton(),
            {
                content: "the payer sees the Checkout QR",
                trigger: ".o_qr_popup img.qr-code",
            },
            {
                content: "a declined attempt shows Checkout's message while the QR stays up",
                trigger: ".o_notification:contains('The card has insufficient funds.')",
            },
            {
                content: "the payer's next attempt pays the same QR",
                trigger: ".o_qr_popup img.qr-code",
            },
            FeedbackScreen.isShown(),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_checkout_cancel", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPayButton(),
            PaymentScreen.clickPaymentMethod("Timbro Checkout"),
            PaymentScreen.clickSendButton(),
            {
                content: "the payer sees the Checkout QR",
                trigger: ".o_qr_popup img.qr-code",
            },
            Dialog.confirm("Close", ".btn-secondary"),
            {
                content: "ask Checkout to confirm the payment with Force done",
                trigger: ".paymentline_status_actions .paymentline_status_actions_button_force_done",
                run: "click",
            },
            {
                content: "only Checkout can confirm the payment",
                trigger: ".o_notification:contains('Checkout has not confirmed this payment yet.')",
            },
            PaymentScreen.clickCancelButton(),
            {
                content: "the canceled payment can be retried",
                trigger: ".paymentline_status_actions .paymentline_status_actions_button_retry",
            },
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_checkout_refund", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPayButton(),
            PaymentScreen.clickPaymentMethod("Timbro Checkout"),
            PaymentScreen.clickSendButton(),
            FeedbackScreen.isShown(),
            FeedbackScreen.clickNextOrder(),
            ...ProductScreen.clickRefund(),
            TicketScreen.selectOrder("001"),
            ProductScreen.clickNumpad("1"),
            TicketScreen.confirmRefund(),
            PaymentScreen.isShown(),
            PaymentScreen.clickPaymentMethod("Timbro Checkout"),
            PaymentScreen.clickRefundButton(),
            // The return is recorded once Checkout refunds the sale's payment.
            FeedbackScreen.isShown(),
        ].flat(),
});
