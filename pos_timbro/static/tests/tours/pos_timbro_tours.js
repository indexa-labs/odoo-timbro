import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import * as Dialog from "@point_of_sale/../tests/generic_helpers/dialog_util";
import * as FeedbackScreen from "@point_of_sale/../tests/pos/tours/utils/feedback_screen_util";
import * as PaymentScreen from "@point_of_sale/../tests/pos/tours/utils/payment_screen_util";
import * as ProductScreen from "@point_of_sale/../tests/pos/tours/utils/product_screen_util";
import { negate } from "@point_of_sale/../tests/generic_helpers/utils";
import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("pos_timbro_cash_sale", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            {
                content: "the invoice type starts on Consumidor final",
                trigger: ".control-buttons .timbro-document-button:contains('Consumidor final · E32')",
            },
            {
                content: "the register has no QR collection without Checkout",
                trigger: negate(".timbro-checkout-button", ".control-buttons"),
            },
            ProductScreen.clickPayButton(),
            PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
            PaymentScreen.enterPaymentLineAmount("Caja Timbro Cash", "500"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.isShown(),
            FeedbackScreen.checkTicketData({
                cssRules: [
                    { css: ".timbro-fiscal-status", text: "Electronic invoice pending" },
                    { css: ".timbro-checkout-bill", text: "Escanea", negation: true },
                ],
            }),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_checkout_qr", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            {
                content: "start a QR collection",
                trigger: ".control-buttons .timbro-checkout-button:contains('Cobrar con QR')",
                run: "click",
            },
            {
                content: "the dialog shows the payment QR",
                trigger: ".modal img[alt='Código QR para pagar esta cuenta']",
            },
            FeedbackScreen.checkTicketData({
                cssRules: [
                    { css: ".timbro-checkout-bill", text: "Escanea para pagar esta cuenta" },
                    { css: ".timbro-fiscal-status", text: "Factura", negation: true },
                ],
            }),
            Dialog.confirm("Cerrar", ".btn-secondary"),
            {
                content: "the register offers the existing QR collection again",
                trigger: ".control-buttons .timbro-checkout-button:contains('Ver QR')",
                run: "click",
            },
            {
                content: "reopening the active collection shows its payment QR",
                trigger: ".modal img[alt='Código QR para pagar esta cuenta']",
            },
            Dialog.confirm("Revisar ahora", ".btn-secondary"),
            {
                content: "the refresh keeps the QR",
                trigger: ".modal img[alt='Código QR para pagar esta cuenta']",
            },
            {
                content: "the waiting message is shown",
                trigger: ".modal .fw-bold:contains('Esperando el pago')",
            },
            Dialog.confirm("Cancelar cobro", ".btn-outline-danger"),
            {
                content: "the canceled collection hides the cancel action",
                trigger: negate(".btn-outline-danger", ".modal .modal-footer"),
            },
            {
                content: "the canceled message is shown",
                trigger: ".modal .fw-bold:contains('Cobro cancelado. Puedes cobrar otra vez.')",
            },
            Dialog.confirm("Cerrar", ".btn-secondary"),
            {
                content: "the register offers a new QR collection",
                trigger: ".control-buttons .timbro-checkout-button:contains('Cobrar con QR')",
            },
        ].flat(),
});
