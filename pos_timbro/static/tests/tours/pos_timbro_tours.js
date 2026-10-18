import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import * as Dialog from "@point_of_sale/../tests/generic_helpers/dialog_util";
import * as FeedbackScreen from "@point_of_sale/../tests/pos/tours/utils/feedback_screen_util";
import * as PaymentScreen from "@point_of_sale/../tests/pos/tours/utils/payment_screen_util";
import * as ProductScreen from "@point_of_sale/../tests/pos/tours/utils/product_screen_util";
import { registry } from "@web/core/registry";

function fiscalDocumentIs(label) {
    return {
        content: `the fiscal document is ${label}`,
        trigger: `.payment-buttons .o_l10n_do_document:contains('${label}')`,
    };
}

registry.category("web_tour.tours").add("pos_timbro_cash_sale", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPayButton(),
            {
                content: "every Dominican sale is invoiced, so Invoice is on and locked",
                trigger: ".payment-buttons .js_invoice.highlight.disabled",
            },
            fiscalDocumentIs("Factura de Consumo · E32"),
            PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
            PaymentScreen.enterPaymentLineAmount("Caja Timbro Cash", "500"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.isShown(),
            FeedbackScreen.checkTicketData({
                cssRules: [
                    { css: "[name=timbro_fiscal_header]", text: "This receipt is not valid as an invoice yet." },
                ],
            }),
        ].flat(),
});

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
            PaymentScreen.clickForceDoneButton(),
            {
                content: "force done does not mark an unconfirmed Checkout payment as paid",
                trigger: ".paymentline_status_actions .paymentline_status_actions_button_cancel",
            },
            PaymentScreen.clickCancelButton(),
            {
                content: "the canceled payment can be retried",
                trigger: ".paymentline_status_actions .paymentline_status_actions_button_retry",
            },
        ].flat(),
});

