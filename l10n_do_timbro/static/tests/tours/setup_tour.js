import { registry } from "@web/core/registry";

/** A badge of the setup page, once no window covers the page. */
function badge(field, label) {
    return `body:not(:has(.modal)) .o_field_widget[name='${field}']:contains('${label}')`;
}

registry.category("web_tour.tours").add("l10n_do_timbro_setup_not_connected", {
    steps: () => [
        {
            content: "connecting to Timbro is missing",
            trigger: badge("l10n_do_timbro_setup_connect_state", "Missing"),
        },
        {
            content: "Connect is the only highlighted button on the page",
            trigger:
                ".o_form_sheet:not(:has(.btn-primary:not([name='action_l10n_do_timbro_setup_connect']))) " +
                "div[name='l10n_do_timbro_setup_connect'] button.btn-primary[name='action_l10n_do_timbro_setup_connect']",
        },
        {
            content: "the company details wait for the connection, which fills them in",
            trigger: "div[name='l10n_do_fiscal_setup_company'] button.btn-link[name='action_l10n_do_fiscal_setup_company']",
        },
    ],
});

registry.category("web_tour.tours").add("l10n_do_timbro_setup_finish_in_timbro", {
    steps: () => [
        {
            content: "the company is connected to Timbro",
            trigger:
                "div[name='l10n_do_timbro_setup_connect']:not(:has(button)) " +
                ".o_field_widget[name='l10n_do_timbro_setup_connect_state']:contains('Ready')",
        },
        {
            content: "Timbro still needs something, which the owner finishes there and then checks",
            trigger:
                "div[name='l10n_do_timbro_setup_einvoicing']:has(button[name='action_timbro_refresh_readiness']) " +
                "button.btn-primary[name='action_timbro_open_workspace']",
        },
        {
            content: "electronic invoicing is missing",
            trigger: badge("l10n_do_timbro_setup_einvoicing_state", "Missing"),
        },
        {
            content: "the B-series NCFs are an optional step, for contingencies, that nothing marks as missing",
            trigger:
                "div[name='l10n_do_fiscal_setup_optional']:contains('Optional') ~ " +
                "div[name='l10n_do_fiscal_setup_numbering']:contains('B-Series NCFs for Contingencies')",
            run() {
                const section = document.querySelector("div[name='l10n_do_fiscal_setup_numbering']");
                const badges = [...section.querySelectorAll(".badge")].map((badge) => badge.textContent.trim());
                if (badges.includes("Missing")) {
                    throw new Error(`The optional B-series NCFs read as missing: ${badges.join(", ")}`);
                }
            },
        },
        {
            content: "check Timbro again once the business is ready there",
            trigger: "button[name='action_timbro_refresh_readiness']",
            run: "click",
        },
        {
            content: "the page reloads with electronic invoicing in test mode",
            trigger: badge("l10n_do_timbro_setup_einvoicing_state", "Test"),
        },
        {
            content: "the company can make test invoices, which have no fiscal value",
            trigger:
                "div[name='l10n_do_fiscal_setup_ready']:contains('You can make test invoices')" +
                ":not(:contains('Your company is ready to invoice'))",
        },
        {
            content: "switch to live mode",
            trigger: "div[name='l10n_do_timbro_setup_einvoicing'] button.btn-link[name='action_timbro_switch_to_live']",
            run: "click",
        },
        {
            content: "confirm that invoices now have fiscal value",
            trigger: ".o_dialog:last:contains('Switch to live mode?') .modal-footer button.btn-primary",
            run: "click",
        },
        {
            content: "the page reloads with electronic invoicing ready in live mode",
            trigger: badge("l10n_do_timbro_setup_einvoicing_state", "Ready"),
        },
        {
            content: "the company can invoice",
            trigger:
                "div[name='l10n_do_fiscal_setup_ready']:contains('Your company is ready to invoice') " +
                "button[name='action_l10n_do_fiscal_create_invoice']",
        },
    ],
});
