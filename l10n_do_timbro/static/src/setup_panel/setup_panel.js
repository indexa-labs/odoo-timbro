import { Component, usePlugin, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { TourPlugin } from "@web_tour/tour_plugin";

/** The Timbro setup steps with their state, and the guided tour that walks them. */
export class TimbroSetupPanel extends Component {
    static template = "l10n_do_timbro.SetupPanel";
    props = useProps(standardFieldProps);

    setup() {
        this.action = useService("action");
        this.orm = useService("orm");
        this.tour = usePlugin(TourPlugin);
    }

    get panel() {
        return this.props.record.data[this.props.name];
    }

    async openStep(step) {
        const action = await this.orm.call("onboarding.onboarding.step", step.action, []);
        this.action.doAction(action);
    }

    startTour() {
        this.tour.startTour("l10n_do_timbro_setup_tour", { mode: "manual", fromDB: true, redirect: false });
    }
}

registry.category("fields").add("l10n_do_timbro_setup_panel", { component: TimbroSetupPanel });
