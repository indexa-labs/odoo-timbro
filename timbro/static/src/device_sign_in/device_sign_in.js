import { Component, onMounted, onWillDestroy, proxy, useProps } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardWidgetProps } from "@web/views/widgets/standard_widget_props";

/** Opens Timbro for a device-code sign-in and asks Odoo, at Timbro's interval, until it has an outcome. */
export class TimbroDeviceSignIn extends Component {
    static template = "timbro.DeviceSignIn";
    props = useProps(standardWidgetProps);

    setup() {
        this.action = useService("action");
        this.orm = useService("orm");
        this.state = proxy({ opened: false, status: "pending", message: "" });
        onMounted(() => {
            this.openTimbro();
            this.wait(this.props.record.data.interval);
        });
        onWillDestroy(() => browser.clearTimeout(this.timeout));
    }

    get url() {
        return this.props.record.data.verification_url;
    }

    /** Browsers may block a tab opened without a click; the button then opens it. */
    openTimbro() {
        const tab = browser.open(this.url, "_blank");
        if (tab) {
            tab.opener = null;
            this.state.opened = true;
        }
    }

    wait(seconds) {
        this.timeout = browser.setTimeout(() => this.poll(), seconds * 1000);
    }

    async poll() {
        const outcome = await this.orm.call("timbro.sign.in", "poll_approval", [[this.props.record.resId]]);
        if (outcome.status === "pending") {
            this.wait(outcome.interval);
        } else if (outcome.status === "connected") {
            await this.action.doAction(outcome.action);
        } else {
            Object.assign(this.state, { status: outcome.status, message: outcome.message });
        }
    }
}

registry.category("view_widgets").add("timbro_device_sign_in", { component: TimbroDeviceSignIn });
