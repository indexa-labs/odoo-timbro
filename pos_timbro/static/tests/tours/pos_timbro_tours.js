import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import * as Dialog from "@point_of_sale/../tests/generic_helpers/dialog_util";
import * as FeedbackScreen from "@point_of_sale/../tests/pos/tours/utils/feedback_screen_util";
import * as PaymentScreen from "@point_of_sale/../tests/pos/tours/utils/payment_screen_util";
import * as ProductScreen from "@point_of_sale/../tests/pos/tours/utils/product_screen_util";
import * as TicketScreen from "@point_of_sale/../tests/pos/tours/utils/ticket_screen_util";
import * as TextInputPopup from "@point_of_sale/../tests/generic_helpers/text_input_popup_util";
import * as Order from "@point_of_sale/../tests/generic_helpers/order_widget_util";
import * as Numpad from "@point_of_sale/../tests/generic_helpers/numpad_util";
import { inLeftSide } from "@point_of_sale/../tests/pos/tours/utils/common";
import { negate } from "@point_of_sale/../tests/generic_helpers/utils";
import { registry } from "@web/core/registry";

registry.category("web_tour.tours").add("pos_timbro_sale_readiness_blocked", {
    steps: () => [
        Chrome.startPoS(),
        Dialog.confirm("Open Register"),
        ProductScreen.clickDisplayedProduct("Timbro POS good"),
        ProductScreen.clickPayButton(false),
        { trigger: ".modal:contains('E32 invoicing is unavailable')" },
        Dialog.confirm(),
        { trigger: negate(".payment-screen", ".pos-content") },
        {
            trigger: ".control-buttons .timbro-checkout-button:contains('Cobrar con QR')",
            run: "click",
        },
        { trigger: ".modal:contains('E32 invoicing is unavailable')" },
        Dialog.confirm(),
    ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_sale_readiness_blocked_es_phone", {
    steps: () => [
        Chrome.startPoS(),
        ProductScreen.clickDisplayedProduct("Timbro POS good"),
        { trigger: ".btn-switchpane.pay-button", run: "click" },
        {
            trigger: ".modal[role='dialog']:contains('La facturación E32 no está disponible')",
            run() {
                const body = document.querySelector(".modal-body");
                if (body.scrollWidth > body.clientWidth) {
                    throw new Error("The Spanish readiness message overflows the phone dialog");
                }
                if (!document.querySelector(".modal").contains(document.activeElement)) {
                    throw new Error("Keyboard focus must stay inside the readiness dialog");
                }
            },
        },
        Dialog.confirm(),
        { trigger: negate(".payment-screen", ".pos-content") },
        inLeftSide([
            ...ProductScreen.clickControlButtonMore(),
            { trigger: ".control-buttons-modal .timbro-checkout-button", run: "click" },
            { trigger: ".modal:contains('La facturación E32 no está disponible')" },
            Dialog.confirm(),
        ]),
    ].flat(),
});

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

registry.category("web_tour.tours").add("pos_timbro_credit_fiscal_mixed_tenders", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPartnerButton(),
            ProductScreen.clickCustomer("Cliente Crédito Fiscal"),
            {
                content: "a customer with an RNC switches the invoice to Crédito fiscal",
                trigger: ".control-buttons .timbro-document-button:contains('Crédito fiscal · E31')",
            },
            ProductScreen.clickPayButton(),
            PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
            PaymentScreen.enterPaymentLineAmount("Caja Timbro Cash", "100", true, { remaining: "18.00" }),
            PaymentScreen.clickPaymentMethod("Tarjeta", true, { remaining: "0.00" }),
            PaymentScreen.clickValidate(),
            FeedbackScreen.isShown(),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_special_regime_cash_sale", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS exento"),
            {
                content: "an anonymous sale does not offer Regímenes especiales",
                trigger: ".control-buttons .timbro-document-button:contains('Consumidor final · E32')",
                run: "click",
            },
            {
                content: "the anonymous choices leave E44 out",
                trigger:
                    ".modal:has(.selection-item:contains('Consumidor final · E32')):not(:has(.selection-item:contains('Regímenes especiales · E44')))",
            },
            Dialog.cancel(),
            {
                content: "the QR collection is offered for Consumidor final",
                trigger: ".control-buttons .timbro-checkout-button:contains('Cobrar con QR')",
            },
            ProductScreen.clickPartnerButton(),
            ProductScreen.clickCustomer("Cliente Régimen Especial"),
            {
                content: "open the invoice type for the special regime customer",
                trigger: ".control-buttons .timbro-document-button:contains('Crédito fiscal · E31')",
                run: "click",
            },
            {
                content: "choose Regímenes especiales",
                trigger: ".modal .selection-item:contains('Regímenes especiales · E44')",
                run: "click",
            },
            {
                content: "choose the legal basis",
                trigger: ".modal .selection-item:contains('Ley especial')",
                run: "click",
            },
            TextInputPopup.inputText("Ley 8-90"),
            Dialog.confirm("Apply"),
            {
                content: "the invoice type shows E44",
                trigger: ".control-buttons .timbro-document-button:contains('Regímenes especiales · E44')",
            },
            {
                content: "the QR collection is hidden for E44",
                trigger: negate(".timbro-checkout-button", ".control-buttons"),
            },
            ProductScreen.clickPayButton(),
            {
                content: "the QR tender is not offered for E44",
                trigger: negate(".paymentmethod:contains('Cobro con QR')", ".paymentmethods"),
            },
            PaymentScreen.clickPaymentMethod("Caja QR Cash"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.isShown(),
            FeedbackScreen.checkTicketData({
                cssRules: [{ css: ".timbro-fiscal-status", text: "Electronic invoice pending" }],
            }),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_export_cash_sale", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPartnerButton(),
            ProductScreen.clickCustomer("Importadora del Norte"),
            {
                content: "a foreign customer stays on Consumidor final",
                trigger: ".control-buttons .timbro-document-button:contains('Consumidor final · E32')",
                run: "click",
            },
            {
                content: "the foreign customer is offered Exportación but not Crédito fiscal",
                trigger:
                    ".modal:has(.selection-item:contains('Exportación · E46')):not(:has(.selection-item:contains('Crédito fiscal · E31')))",
            },
            {
                content: "choose Exportación",
                trigger: ".modal .selection-item:contains('Exportación · E46')",
                run: "click",
            },
            {
                content: "choose the exporter kind",
                trigger: ".modal .selection-item:contains('Empresa de zona franca')",
                run: "click",
            },
            TextInputPopup.inputText("CNZFE 123-2026"),
            Dialog.confirm("Apply"),
            {
                content: "the invoice type shows E46",
                trigger: ".control-buttons .timbro-document-button:contains('Exportación · E46')",
            },
            {
                content: "the QR collection is hidden for E46",
                trigger: negate(".timbro-checkout-button", ".control-buttons"),
            },
            ProductScreen.clickPayButton(),
            PaymentScreen.clickPaymentMethod("Caja QR Cash"),
            PaymentScreen.clickValidate(),
            {
                content: "a line with ITBIS 18 is blocked before payment",
                trigger:
                    ".modal .modal-body:contains('Para exportación, todas las líneas deben llevar ITBIS tasa cero, sin impuestos adicionales.')",
            },
            Dialog.confirm(),
            PaymentScreen.clickBackToProductScreen(),
            inLeftSide([
                ...Order.hasLine({ productName: "Timbro POS good", run: "click" }),
                Numpad.click("⌫"),
                Numpad.click("⌫"),
                ...Order.doesNotHaveLine(),
            ]),
            ProductScreen.clickDisplayedProduct("Timbro POS tasa cero"),
            ProductScreen.clickPayButton(),
            PaymentScreen.clickValidate(),
            FeedbackScreen.isShown(),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_consumer_identity_threshold", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS premium"),
            ProductScreen.clickPayButton(),
            PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
            PaymentScreen.clickValidate(),
            {
                content: "an anonymous sale of RD$250,000.00 is blocked before payment",
                trigger:
                    ".modal .modal-body:contains('Para ventas de RD$250,000 o más, agrega el RNC o la cédula del cliente.')",
            },
            Dialog.confirm(),
            PaymentScreen.clickPartnerButton(),
            PaymentScreen.clickCustomer("Cliente Crédito Fiscal"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.isShown(),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_per_line_rounding_is_blocked_before_payment", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS incluido 25 A"),
            ProductScreen.clickDisplayedProduct("Timbro POS incluido 25 B"),
            ProductScreen.clickPayButton(),
            PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
            PaymentScreen.clickValidate(),
            {
                content:
                    "a company that rounds per line would total RD$7.62 of ITBIS where Timbro computes RD$7.63",
                trigger: ".modal .modal-body:contains('redondea el impuesto en cada línea')",
            },
            Dialog.confirm(),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_per_line_rounding_refuses_qr", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS incluido 25 A"),
            ProductScreen.clickDisplayedProduct("Timbro POS incluido 25 B"),
            {
                content: "start a QR collection",
                trigger: ".control-buttons .timbro-checkout-button:contains('Cobrar con QR')",
                run: "click",
            },
            {
                content: "a company that rounds per line gets no QR for a sale Timbro would total differently",
                trigger: ".modal .modal-body:contains('redondea el impuesto en cada línea')",
            },
            Dialog.confirm(),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_inexact_unit_price_is_blocked_before_payment", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS 19.99"),
            ProductScreen.addDiscount("12.5"),
            ...inLeftSide(Order.hasLine({ productName: "Timbro POS 19.99", price: "20.64" })),
            ProductScreen.clickPayButton(),
            PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
            PaymentScreen.clickValidate(),
            {
                content: "19.99 at 12.5% needs five decimals per unit, which the DGII does not allow",
                trigger: ".modal .modal-body:contains('más de cuatro decimales por unidad')",
            },
            Dialog.confirm(),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_inexact_unit_price_refuses_qr", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS 19.99"),
            ProductScreen.addDiscount("12.5"),
            ...inLeftSide(Order.hasLine({ productName: "Timbro POS 19.99", price: "20.64" })),
            {
                content: "start a QR collection",
                trigger: ".control-buttons .timbro-checkout-button:contains('Cobrar con QR')",
                run: "click",
            },
            {
                content: "a price that needs five decimals per unit gets no QR",
                trigger: ".modal .modal-body:contains('más de cuatro decimales por unidad')",
            },
            Dialog.confirm(),
        ].flat(),
});

function payPriceIncludedCart(products) {
    return [
        ...products.map((product) => ProductScreen.clickDisplayedProduct(product)),
        ProductScreen.clickPayButton(),
        PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
        PaymentScreen.clickValidate(),
        FeedbackScreen.isShown(),
        FeedbackScreen.clickNextOrder(),
    ].flat();
}

registry.category("web_tour.tours").add("pos_timbro_price_included_carts_are_paid", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            payPriceIncludedCart(["Timbro POS incluido 25 A", "Timbro POS incluido 25 B"]),
            payPriceIncludedCart([
                "Timbro POS incluido 10 A",
                "Timbro POS incluido 10 B",
                "Timbro POS incluido 10 C",
            ]),
            payPriceIncludedCart(["Timbro POS incluido 100 A"]),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_readiness_warning", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            {
                content: "the register warns about the document type that is not ready",
                trigger:
                    ".o_notification:contains('Todavía no puedes emitir Notas de Crédito (E34). Las ventas a Consumidor final, con Crédito fiscal y a entidades gubernamentales sí funcionan.')",
            },
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPayButton(),
            PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.isShown(),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_absent_without_timbro", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Desk Pad"),
            {
                content: "a register without Timbro shows no Timbro control",
                trigger: negate(
                    ".timbro-document-button, .timbro-checkout-button",
                    ".product-screen:has(.control-buttons)"
                ),
            },
            ProductScreen.clickPayButton(),
            PaymentScreen.clickPaymentMethod("Bank"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.isShown(),
            FeedbackScreen.checkTicketData({
                cssRules: [{ css: ".timbro-fiscal-status", text: "Factura", negation: true }],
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

registry.category("web_tour.tours").add("pos_timbro_checkout_qr_reload", {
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
                content: "the dialog shows the stored payment QR",
                trigger: ".modal img[alt='Código QR para pagar esta cuenta']",
            },
            Dialog.confirm("Cerrar", ".btn-secondary"),
            {
                content: "reload the POS with its active QR collection",
                trigger: ".control-buttons .timbro-checkout-button:contains('Ver QR')",
                run: () => window.location.reload(),
                expectUnloadPage: true,
            },
            {
                content: "the reloaded register restores the existing QR action",
                trigger: ".control-buttons .timbro-checkout-button:contains('Ver QR')",
            },
            {
                content: "reopen the existing QR collection",
                trigger: ".control-buttons .timbro-checkout-button:contains('Ver QR')",
                run: "click",
            },
            {
                content: "the reloaded register shows the stored payment QR",
                trigger: ".modal img[alt='Código QR para pagar esta cuenta']",
            },
            Dialog.confirm("Cerrar", ".btn-secondary"),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_phone_controls", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            inLeftSide([
                ...ProductScreen.clickControlButtonMore(),
                {
                    content: "the phone actions offer the invoice type",
                    trigger: ".control-buttons-modal .timbro-document-button:contains('Consumidor final · E32')",
                    run: "click",
                },
                {
                    content: "keep Consumidor final",
                    trigger: ".modal .selection-item:contains('Consumidor final · E32')",
                    run: "click",
                },
                ...ProductScreen.clickControlButtonMore(),
                {
                    content: "the phone actions offer the QR collection",
                    trigger: ".control-buttons-modal .timbro-checkout-button:contains('Cobrar con QR')",
                    run: "click",
                },
                {
                    content: "the dialog shows the payment QR",
                    trigger: ".modal img[alt='Código QR para pagar esta cuenta']",
                },
                Dialog.confirm("Cerrar", ".btn-secondary"),
            ]),
        ].flat(),
});

function startRefundOfTheSale() {
    return [
        Chrome.startPoS(),
        ...ProductScreen.clickRefund(),
        {
            content: "select the paid sale",
            trigger: ".ticket-screen .order-row:contains('118.00')",
            run: "click",
        },
        inLeftSide(Order.hasLine({ productName: "Timbro POS good", withClass: ".selected" })),
        ProductScreen.clickNumpad("1"),
        TicketScreen.confirmRefund(),
    ].flat();
}

registry.category("web_tour.tours").add("pos_timbro_refund_waits_for_the_invoice", {
    steps: () =>
        [
            startRefundOfTheSale(),
            {
                content: "the refund is refused before any money is returned",
                trigger:
                    ".modal .modal-body:contains('Esta venta todavía no tiene su factura aceptada. Espera a que esté emitida y vuelve a intentar el reembolso.')",
            },
            Dialog.confirm(),
            {
                content: "the register stays on the refund list",
                trigger: ".ticket-screen",
            },
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_refund_of_an_issued_sale", {
    steps: () =>
        [
            startRefundOfTheSale(),
            PaymentScreen.isShown(),
            PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.isShown(),
            FeedbackScreen.checkTicketData({
                cssRules: [{ css: ".timbro-fiscal-status", text: "Factura", negation: true }],
            }),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_refund_of_an_issued_sale_from_b_session", {
    steps: () =>
        [
            startRefundOfTheSale(),
            PaymentScreen.isShown(),
            {
                content: "the refund keeps its original E-series route in a B-series session",
                trigger: ".payment-screen",
                run() {
                    const refund = odoo.__WOWL_DEBUG__.root.env.services.pos.getOrder();
                    if (refund.l10n_do_pos_fiscal_family !== "e" || refund.timbro_document_code) {
                        throw new Error("The cashier refund must retain the original E-series route without a new document type");
                    }
                },
            },
            PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.isShown(),
        ].flat(),
});

const fiscalFamilyConfigRefusalSteps = (expectedLabels, expectedError) => [
    {
        trigger: ".o_form_view",
        run() {
            if (!document.querySelector(".o_field_widget[name='l10n_do_pos_fiscal_family'] input")) {
                throw new Error("The POS manager must be able to edit the fiscal-family setting");
            }
        },
    },
    {
        trigger: ".o_field_widget[name='l10n_do_pos_fiscal_family'] input.o_select_menu_toggler",
        run() {
            const setting = document.querySelector(".o_field_widget[name='l10n_do_pos_fiscal_family']");
            const label = document.querySelector("#l10n_do_pos_fiscal_family_setting")?.textContent || "";
            const option = setting.querySelector("input.o_select_menu_toggler")?.value || "";
            setting.scrollIntoView({ block: "center" });
            const box = setting.getBoundingClientRect();
            if (!label.includes(expectedLabels[0])) {
                throw new Error(`The fiscal-family field label was not rendered: ${label}`);
            }
            if (!option.includes(expectedLabels[1])) {
                throw new Error(`The saved E-series option was not rendered: ${option}`);
            }
            if (box.width <= 0 || box.right > document.documentElement.clientWidth) {
                throw new Error("The fiscal-family selector does not fit the 375-pixel form");
            }
            if (box.top < 0 || box.bottom > window.innerHeight) {
                throw new Error("The fiscal-family selector is not reachable on the 375-pixel form");
            }
        },
    },
    {
        trigger: ".o_field_widget[name='l10n_do_pos_fiscal_family'] input.o_select_menu_toggler",
        run: "click",
    },
    {
        trigger: ".o_clear_button",
        run: "click",
    },
    {
        trigger: ".o_form_status_indicator_buttons:not(.invisible) .o_form_button_save:visible",
        run: "press Alt+s",
    },
    {
        trigger: ".o_error_dialog [role='alert']",
        run() {
            const dialog = document.querySelector(".o_error_dialog");
            const alert = dialog?.querySelector("[role='alert']");
            if (!alert?.textContent.includes(expectedError)) {
                throw new Error(`The pending fiscal route refusal was not rendered: ${alert?.textContent}`);
            }
            if (dialog.scrollWidth > dialog.clientWidth + 1) {
                throw new Error("The pending fiscal route refusal overflows the 375-pixel dialog");
            }
            if (!dialog.contains(document.activeElement)) {
                throw new Error("Keyboard focus must stay inside the pending fiscal route dialog");
            }
        },
    },
    {
        trigger: ".o_error_dialog .btn-primary",
        run: "click",
    },
    {
        trigger: ".o_form_status_indicator_buttons:not(.invisible) .o_form_button_cancel:visible",
        run: "click",
    },
    {
        trigger: ".o_form_view",
        async run({ waitUntil }) {
            await waitUntil(
                () => {
                    const route = document.querySelector(
                        ".o_field_widget[name='l10n_do_pos_fiscal_family'] input"
                    );
                    return !document.querySelector(".o_form_dirty") && route?.value.includes(expectedLabels[1]);
                },
                { timeout: 3000, message: "Discard did not restore the saved fiscal family" }
            );
            const dirty = document.querySelector(".o_form_dirty");
            const route = document.querySelector(".o_field_widget[name='l10n_do_pos_fiscal_family'] input");
            if (dirty) {
                throw new Error(`Discard left the form dirty; value=${route?.value}; class=${dirty.className}`);
            }
            if (!route?.value.includes(expectedLabels[1])) {
                throw new Error(`Discard did not restore the saved fiscal family: ${route?.value}`);
            }
        },
    },
];

registry.category("web_tour.tours").add("pos_timbro_family_change_refusal_en_phone", {
    steps: () =>
        fiscalFamilyConfigRefusalSteps(
            ["Fiscal document family", "E-series (e-CF)"],
            "Resolve pending fiscal outcomes before changing the fiscal document family."
        ),
});

registry.category("web_tour.tours").add("pos_timbro_family_change_refusal_es_phone", {
    steps: () =>
        fiscalFamilyConfigRefusalSteps(
            ["Familia de documentos fiscales", "Serie E (e-CF)"],
            "Resuelve los resultados fiscales pendientes antes de cambiar la familia de documentos fiscales."
        ),
});
