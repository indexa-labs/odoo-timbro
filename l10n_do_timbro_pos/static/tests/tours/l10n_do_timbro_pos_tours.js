import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import * as Dialog from "@point_of_sale/../tests/generic_helpers/dialog_util";
import * as FeedbackScreen from "@point_of_sale/../tests/pos/tours/utils/feedback_screen_util";
import * as PartnerList from "@point_of_sale/../tests/pos/tours/utils/partner_list_util";
import * as PaymentScreen from "@point_of_sale/../tests/pos/tours/utils/payment_screen_util";
import * as ProductScreen from "@point_of_sale/../tests/pos/tours/utils/product_screen_util";
import { registry } from "@web/core/registry";

function fiscalDocumentIs(label) {
    return {
        content: `the fiscal document is ${label}`,
        trigger: `.payment-buttons .o_l10n_do_document:contains('${label}')`,
    };
}

registry.category("web_tour.tours").add("l10n_do_timbro_pos_cash_sale", {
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

registry.category("web_tour.tours").add("l10n_do_timbro_pos_credit_invoice_ticket", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickDisplayedProduct("Timbro POS exempt"),
            ProductScreen.clickPayButton(),
            {
                content: "open the fiscal document choices",
                trigger: ".payment-buttons .o_l10n_do_document",
                run: "click",
            },
            {
                content: "choose a Factura de Crédito Fiscal",
                trigger: ".modal .selection-item:contains('Factura de Crédito Fiscal · E31')",
                run: "click",
            },
            PartnerList.searchCustomerValue("101850043"),
            PartnerList.clickPartner("Cliente Crédito Fiscal"),
            fiscalDocumentIs("Factura de Crédito Fiscal · E31"),
            PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
            PaymentScreen.clickValidate(),
            FeedbackScreen.isShown(),
            FeedbackScreen.printTicket("Full Receipt"),
            {
                content: "the register prints once the DGII accepts the e-CF",
                trigger: ".feedback-screen .o_l10n_do_fiscal_document:contains('E310000000001')",
            },
            // Informe Técnico e-CF 18.2.1C and 18.2.2: the buyer once, in the fiscal header, and "E" on exempt lines.
            FeedbackScreen.checkTicketData({
                orderlines: [
                    {
                        name: "Timbro POS good",
                        cssRules: [{ css: ".name", text: "E Timbro POS good", negation: true }],
                    },
                    { name: "E Timbro POS exempt" },
                ],
                cssRules: [
                    {
                        css: "[name=timbro_fiscal_header]",
                        text: "Razón Social Cliente: Cliente Crédito Fiscal",
                    },
                    { css: "[name=timbro_fiscal_header]", text: "RNC Cliente: 101850043" },
                    { css: "[name=partner_info]", text: "Cliente Crédito Fiscal", negation: true },
                ],
            }),
        ].flat(),
});

function cashSale(products, total) {
    return [
        ...products.flatMap((product) => ProductScreen.clickDisplayedProduct(product)),
        ProductScreen.totalAmountIs(total),
        ProductScreen.clickPayButton(),
        PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
        PaymentScreen.clickValidate(),
        FeedbackScreen.isShown(),
        FeedbackScreen.clickNextOrder(),
    ].flat();
}

registry.category("web_tour.tours").add("l10n_do_timbro_pos_legal_tip_by_preset", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            cashSale(["Pizza de prueba"], "128.00"),
            ProductScreen.selectPreset("Comer aquí", "Para llevar"),
            cashSale(["Pizza de prueba", "Agua de prueba"], "168.00"),
            ProductScreen.selectPreset("Comer aquí", "Entrega"),
            cashSale(["Pizza de prueba"], "218.00"),
        ].flat(),
});
