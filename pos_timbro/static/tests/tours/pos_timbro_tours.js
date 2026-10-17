import * as Chrome from "@point_of_sale/../tests/pos/tours/utils/chrome_util";
import * as Dialog from "@point_of_sale/../tests/generic_helpers/dialog_util";
import * as FeedbackScreen from "@point_of_sale/../tests/pos/tours/utils/feedback_screen_util";
import * as PartnerList from "@point_of_sale/../tests/pos/tours/utils/partner_list_util";
import * as PaymentScreen from "@point_of_sale/../tests/pos/tours/utils/payment_screen_util";
import * as ProductScreen from "@point_of_sale/../tests/pos/tours/utils/product_screen_util";
import * as TicketScreen from "@point_of_sale/../tests/pos/tours/utils/ticket_screen_util";
import { registry } from "@web/core/registry";

function fiscalDocumentIs(label) {
    return {
        content: `the fiscal document is ${label}`,
        trigger: `.payment-buttons .o_l10n_do_document:contains('${label}')`,
    };
}

function chooseFiscalDocument(label) {
    return [
        {
            content: "open the fiscal document choices",
            trigger: ".payment-buttons .o_l10n_do_document",
            run: "click",
        },
        {
            content: `choose ${label}`,
            trigger: `.selection-item:contains('${label}')`,
            run: "click",
        },
    ];
}

function payCashAndValidate() {
    return [
        PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
        PaymentScreen.clickValidate(),
        FeedbackScreen.isShown(),
    ].flat();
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
                cssRules: [{ css: ".timbro-fiscal-status", text: "Electronic invoice pending" }],
            }),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_fiscal_documents", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            // An anonymous sale is a consumer invoice to the final consumer.
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPayButton(),
            fiscalDocumentIs("Factura de Consumo · E32"),
            payCashAndValidate(),
            FeedbackScreen.clickNextOrder(),
            // Fiscal credit asks for the customer first.
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPayButton(),
            chooseFiscalDocument("Factura de Crédito Fiscal · E31"),
            PartnerList.searchCustomerValue("101850043"),
            PartnerList.clickPartner("Cliente Crédito Fiscal"),
            fiscalDocumentIs("Factura de Crédito Fiscal · E31"),
            payCashAndValidate(),
            FeedbackScreen.clickNextOrder(),
            // The same customer can take a government invoice; the register asks once for the entity.
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPartnerButton(),
            PartnerList.clickPartner("Cliente Crédito Fiscal"),
            ProductScreen.clickPayButton(),
            fiscalDocumentIs("Factura de Crédito Fiscal · E31"),
            chooseFiscalDocument("Comprobante Gubernamental · E45"),
            {
                content: "the customer has no government entity yet, so choose it once",
                trigger: ".selection-item:contains('Central government')",
                run: "click",
            },
            fiscalDocumentIs("Comprobante Gubernamental · E45"),
            payCashAndValidate(),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_credit_sale", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPayButton(),
            chooseFiscalDocument("Factura de Crédito Fiscal · E31"),
            PartnerList.searchCustomerValue("101850043"),
            PartnerList.clickPartner("Cliente Crédito Fiscal"),
            fiscalDocumentIs("Factura de Crédito Fiscal · E31"),
            payCashAndValidate(),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_reload_and_reprint_return", {
    steps: () =>
        [
            Chrome.startPoS(),
            ProductScreen.clickRefund(),
            TicketScreen.search("Customer", "Cliente Crédito Fiscal"),
            {
                content: "select the sale",
                trigger: ".ticket-screen .order-row:contains('Cliente Crédito Fiscal'):contains('Paid')",
                run: "click",
            },
            ProductScreen.clickNumpad("1"),
            TicketScreen.confirmRefund(),
            PaymentScreen.isShown(),
            payCashAndValidate(),
            {
                content: "the cashier reloads the register right after the return",
                trigger: ".feedback-screen",
                run: () => window.location.reload(),
                expectUnloadPage: true,
            },
            ProductScreen.clickRefund(),
            TicketScreen.search("Customer", "Cliente Crédito Fiscal"),
            TicketScreen.nbOrdersIs(2),
            {
                content: "select the return",
                trigger: ".ticket-screen .order-row:contains('Cliente Crédito Fiscal'):contains('-')",
                run: "click",
            },
            TicketScreen.clickControlButton("Receipt"),
            // Reprinting twice reads the restored order lines again.
            TicketScreen.clickControlButton("Receipt"),
            TicketScreen.isReady(),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_consumer_return", {
    steps: () =>
        [
            Chrome.startPoS(),
            ProductScreen.clickRefund(),
            TicketScreen.filterIs("Paid"),
            {
                content: "select the consumer sale",
                trigger: ".ticket-screen .order-row:contains('Consumidor POS sin RNC'):contains('Paid')",
                run: "click",
            },
            ProductScreen.clickNumpad("1"),
            TicketScreen.confirmRefund(),
            PaymentScreen.isShown(),
            {
                content: "a return is invoiced too, as a credit note",
                trigger: ".payment-buttons .js_invoice.highlight.disabled",
            },
            payCashAndValidate(),
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_buyer_details", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPayButton(),
            chooseFiscalDocument("Factura de Crédito Fiscal · E31"),
            PartnerList.searchCustomer("131246796"),
            {
                content: "create a customer from the searched RNC",
                trigger: ".modal-header .btn-primary:contains('Create')",
                run: "click",
            },
            {
                content: "the searched RNC fills the tax ID, not the phone",
                trigger: ".o_dialog .o_field_widget[name='vat'] input:value(131246796)",
            },
            {
                content: "discard the new customer",
                trigger: ".o_dialog .o_form_button_cancel",
                run: "click",
            },
            PartnerList.searchCustomerValue("Cliente RNC errado"),
            PartnerList.clickPartner("Cliente RNC errado"),
            fiscalDocumentIs("Factura de Crédito Fiscal · E31"),
            PaymentScreen.clickPaymentMethod("Caja Timbro Cash"),
            PaymentScreen.clickValidate(),
            Dialog.is({ title: "Customer details needed" }),
            Dialog.confirm(),
            {
                content: "the customer's details open to correct the RNC",
                trigger: ".o_dialog .o_form_view .o_field_widget[name='l10n_do_default_document']",
            },
            {
                content: "close the customer's details",
                trigger: ".o_dialog .o_form_button_cancel",
                run: "click",
            },
            PaymentScreen.isShown(),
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

registry.category("web_tour.tours").add("pos_timbro_quick_pay_buyer_check", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPayButton(),
            chooseFiscalDocument("Factura de Crédito Fiscal · E31"),
            PartnerList.searchCustomerValue("Cliente RNC errado"),
            PartnerList.clickPartner("Cliente RNC errado"),
            {
                content: "choose Checkout before fixing the customer's RNC",
                trigger: ".paymentmethods .button.paymentmethod .payment-name:contains('Timbro Checkout')",
                run: "click",
            },
            Dialog.is({ title: "Customer details needed" }),
            {
                content: "no Checkout payment line was added",
                trigger: ".payment-screen:not(:has(.paymentline))",
            },
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_directory_customer", {
    steps: () =>
        [
            Chrome.startPoS(),
            Dialog.confirm("Open Register"),
            ProductScreen.clickDisplayedProduct("Timbro POS good"),
            ProductScreen.clickPartnerButton(),
            PartnerList.searchCustomer("131246796"),
            {
                content: "no customer has this RNC, so the taxpayer directory offers it as one tap",
                trigger:
                    ".modal .o_l10n_do_directory_match .o_l10n_do_directory_taxpayer:contains('FERRETERIA DIRECTORIO SRL'):contains('RNC 131246796')",
                run: "click",
            },
            ProductScreen.customerIsSelected("FERRETERIA DIRECTORIO SRL"),
            ProductScreen.clickPayButton(),
            fiscalDocumentIs("Factura de Crédito Fiscal · E31"),
            payCashAndValidate(),
        ].flat(),
});

function searchRncInCustomers() {
    return [
        Chrome.startPoS(),
        Dialog.confirm("Open Register"),
        ProductScreen.clickDisplayedProduct("Timbro POS good"),
        ProductScreen.clickPartnerButton(),
        PartnerList.searchCustomer("131246796"),
    ];
}

registry.category("web_tour.tours").add("pos_timbro_directory_without_create_right", {
    steps: () =>
        [
            ...searchRncInCustomers(),
            {
                content: "give a lookup time to answer",
                trigger: ".modal .partner-list",
                run: () => new Promise((resolve) => setTimeout(resolve, 1000)),
            },
            {
                content: "a cashier who cannot create customers sees no taxpayer directory",
                trigger:
                    ".modal .partner-list:not(:has(.o_l10n_do_directory_match)):not(:has(.o_l10n_do_directory)):not(:has(.o_l10n_do_directory_note))",
            },
        ].flat(),
});

registry.category("web_tour.tours").add("pos_timbro_directory_create_fails", {
    steps: () =>
        [
            ...searchRncInCustomers(),
            {
                content: "add the directory's taxpayer",
                trigger: ".modal .o_l10n_do_directory_match .o_l10n_do_directory_taxpayer",
                run: "click",
            },
            {
                content: "the customer could not be created, so its details open with the RNC",
                trigger: ".o_dialog .o_form_view .o_field_widget[name='vat'] input:value(131246796)",
            },
            {
                content: "and the name from the directory",
                trigger: ".o_dialog .o_form_view .o_field_widget[name='name'] input:value(FERRETERIA DIRECTORIO SRL)",
            },
            {
                content: "close the customer's details",
                trigger: ".o_dialog .o_form_button_cancel",
                run: "click",
            },
        ].flat(),
});
