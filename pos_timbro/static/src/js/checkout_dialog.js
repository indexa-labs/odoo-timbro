import { Component, proxy, t, useProps } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { _t } from "@web/core/l10n/translation";
import { generateQRCodeDataUrl } from "@point_of_sale/utils";

const TERMINAL_STATES = new Set(["succeeded", "canceled", "expired", "declined", "refused", "blocked"]);

export class TimbroCheckoutDialog extends Component {
    static template = "pos_timbro.CheckoutDialog";
    static components = { Dialog };
    props = useProps({
        close: t.function(),
        initialProjection: t.object(),
        onCancel: t.function(),
        onPrint: t.function(),
        onRefresh: t.function(),
    });

    setup() {
        this.state = proxy({
            busy: false,
            error: "",
            projection: { ...this.props.initialProjection },
        });
    }

    get qrCode() {
        const url = this.state.projection.checkoutUrl;
        return url ? generateQRCodeDataUrl(url) : "";
    }

    get canCancel() {
        return Boolean(this.state.projection.canCancel) && !this.state.busy;
    }

    get canPrint() {
        return Boolean(this.state.projection.checkoutUrl) && !this.state.busy;
    }

    get canRefresh() {
        return !this.state.busy && !TERMINAL_STATES.has(this.state.projection.state);
    }

    async refresh() {
        await this._run(this.props.onRefresh);
    }

    async cancelPayment() {
        await this._run(this.props.onCancel);
    }

    async printBill() {
        await this._run(this.props.onPrint, { replaceProjection: false });
    }

    async _run(operation, { replaceProjection = true } = {}) {
        this.state.busy = true;
        this.state.error = "";
        try {
            const projection = await operation();
            if (replaceProjection && projection) {
                Object.assign(this.state.projection, projection);
            }
        } catch (error) {
            this.state.error =
                error?.data?.message || error?.message || _t("No se pudo actualizar el pago");
        } finally {
            this.state.busy = false;
        }
    }
}
