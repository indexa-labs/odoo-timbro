import { registry } from "@web/core/registry";
import { stepUtils } from "@web_tour/tour_utils";

const connection = "#timbro_connection";

registry.category("web_tour.tours").add("l10n_do_timbro_settings_rnc", {
    steps: () => [
        {
            content: "the Timbro setting asks for the company's RNC",
            trigger: `${connection}:contains("Add your company's RNC")`,
        },
        {
            content: "no RNC input sits in the settings",
            trigger: `${connection}:not(:has(input))`,
        },
        { content: "open the company", trigger: `${connection} button[name='action_timbro_open_company']`, run: "click" },
        {
            content: "search the directory by name on the company form",
            trigger: ".o_form_view .o_field_widget[name='name'] input",
            run: "edit sun labs",
        },
        {
            content: "choose the business",
            trigger: ".o-autocomplete--dropdown-item.o_l10n_do_taxpayer_option:contains('SUN LABS SRL')",
            run: "click",
        },
        {
            content: "the suggestion fills the RNC",
            trigger: ".o_form_view .o_field_widget[name='vat'] input:value(133662574)",
        },
        {
            content: "save the company, which reloads the web client",
            trigger: ".o_form_view .o_form_button_save",
            run: "click",
            expectUnloadPage: true,
        },
        {
            content: "the company is saved with its legal name",
            trigger: ".o_form_view .o_form_saved .o_field_widget[name='name'] input:value(SUN LABS SRL)",
        },
        stepUtils.goToUrl("/odoo/action-account.action_account_config"),
        {
            content: "the settings show the business Timbro will connect",
            trigger: `${connection} div[name='timbro_company']:contains('SUN LABS SRL'):contains('133662574')`,
        },
        {
            content: "the setting now asks to connect",
            trigger: `${connection}:contains('Connect Odoo to Timbro') button[name='action_timbro_connect']`,
        },
    ],
});
