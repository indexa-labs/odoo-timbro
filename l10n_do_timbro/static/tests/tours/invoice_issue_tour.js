import { showProductColumn } from "@account/js/tours/tour_utils";
import { registry } from "@web/core/registry";
import { stepUtils } from "@web_tour/tour_utils";

registry.category("web_tour.tours").add("l10n_do_timbro_invoice_issue", {
    steps: () => [
        {
            content: "choose the customer with an RNC",
            trigger: "div.o_field_widget[name=partner_id] input",
            run: "edit Cliente con RNC",
        },
        {
            trigger: ".ui-menu-item a:contains('Cliente con RNC')",
            run: "click",
        },
        {
            trigger: "div[name=invoice_line_ids] .o_field_x2many_list_row_add button",
            run: "click",
        },
        ...showProductColumn(),
        {
            trigger: "div[name=invoice_line_ids] div[name=product_id]",
            run: "click",
        },
        {
            trigger: "div[name=invoice_line_ids] div[name=product_id] input",
            run: "edit Café Timbro",
        },
        {
            trigger: ".ui-menu-item-wrapper:contains('Café Timbro')",
            run: "click",
        },
        ...stepUtils.saveForm(),
        {
            content: "confirm the invoice",
            trigger: "button[name=action_post]",
            run: "click",
        },
        {
            content: "the invoice is posted",
            trigger: ".o_arrow_button_current[data-value=posted]",
        },
    ],
});
