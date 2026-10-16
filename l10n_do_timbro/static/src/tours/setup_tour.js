import { markup } from "@odoo/owl";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { stepUtils } from "@web_tour/tour_utils";

const connection = "#timbro_connection";
const invoicing = "#timbro_invoicing";
const checklist = "#timbro_setup_checklist";
const awayFromSettings = `body:not(:has(${connection}))`;
const addRnc = `${connection} button[name='action_timbro_open_company']`;
const companyForm = ".o_form_view .o_field_widget[name='vat']";
// True from the settings that ask for the RNC until the company form that takes it closes.
const rncFlow = `${addRnc}, ${companyForm}`;
const apiKey = `${connection} div[name='timbro_api_key'] input`;
const connect = `${connection} button[name='action_timbro_connect']`;
const finishInTimbro = `${invoicing} button[name='action_timbro_open_workspace']`;
const sendTestInvoice = `${checklist} button[name='action_timbro_send_test_invoice']`;

/**
 * Reach the Timbro settings from wherever the tour starts or resumes; on Settings these steps are skipped.
 * A step's condition is read as soon as the step becomes current and again while it waits for its
 * trigger, so it must hold both before and after the navigation that reveals the trigger.
 */
function goToTimbroSettings() {
    return [
        {
            ...stepUtils.showAppsMenuItem(),
            isActive: ["community", "desktop", awayFromSettings],
            content: _t("Open the apps menu."),
        },
        {
            isActive: [awayFromSettings],
            trigger: '.o_app[data-menu-xmlid="account.menu_finance"]',
            content: _t("Open Invoicing."),
            tooltipPosition: "bottom",
            run: "click",
        },
        {
            isActive: [awayFromSettings],
            trigger: "button[data-menu-xmlid='account.menu_finance_configuration']",
            content: _t("Open Configuration."),
            tooltipPosition: "bottom",
            run: "click",
        },
        {
            isActive: [awayFromSettings],
            trigger: "a[data-menu-xmlid='account.menu_account_config']",
            content: _t("Open Settings."),
            tooltipPosition: "right",
            run: "click",
        },
        { trigger: connection },
    ];
}

registry.category("web_tour.tours").add("l10n_do_timbro_setup_tour", {
    steps: () => [
        ...goToTimbroSettings(),
        {
            isActive: [rncFlow],
            trigger: addRnc,
            content: _t("Start with your company's RNC."),
            tooltipPosition: "bottom",
            run: "click",
        },
        {
            isActive: [rncFlow],
            trigger: `${companyForm} input`,
            content: _t("Type your RNC and choose your company."),
            tooltipPosition: "bottom",
            run: "edit 133662574",
        },
        {
            isActive: [rncFlow],
            trigger: ".o-autocomplete--dropdown-item.o_l10n_do_taxpayer_option",
            content: _t("Choose your company. Odoo fills in its legal name from the DGII."),
            tooltipPosition: "bottom",
            run: "click",
        },
        {
            isActive: [rncFlow],
            trigger: ".o_form_view .o_form_button_save",
            content: _t("Save the company."),
            tooltipPosition: "bottom",
            run: "click",
        },
        ...goToTimbroSettings(),
        // The key steps apply only while Settings ask for a key; the next steps wait for the connection itself.
        {
            isActive: [apiKey],
            trigger: apiKey,
            content: markup(_t("Paste the API key you created in Timbro, under <b>Developer keys</b>.")),
            tooltipPosition: "bottom",
            run: "edit sk_test_tour",
        },
        {
            isActive: [connect],
            trigger: connect,
            content: _t("Click Connect."),
            tooltipPosition: "bottom",
            run: "click",
        },
        { trigger: invoicing },
        {
            isActive: [finishInTimbro],
            trigger: finishInTimbro,
            content: _t("The checklist below shows what Timbro still needs. Finish it in Timbro."),
            tooltipPosition: "bottom",
            run: "click",
        },
        {
            isActive: [finishInTimbro],
            trigger: `${connection} button[name='action_timbro_refresh_readiness']`,
            content: _t("When you finish in Timbro, check again here."),
            tooltipPosition: "bottom",
            run: "click",
        },
        { trigger: `${invoicing} button[name='action_timbro_open_invoices']` },
        {
            isActive: [sendTestInvoice],
            trigger: sendTestInvoice,
            content: _t("Send a test e-CF. It goes to the DGII's test environment and has no fiscal value."),
            tooltipPosition: "top",
            run: "click",
        },
        { isActive: [sendTestInvoice], trigger: `${checklist} .o_timbro_test_invoice` },
    ],
});
