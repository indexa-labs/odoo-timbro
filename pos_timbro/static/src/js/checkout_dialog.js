/** @odoo-module **/

import { Component, useState } from "@odoo/owl";
import { Dialog } from "@web/core/dialog/dialog";
import { generateQRCodeDataUrl } from "@point_of_sale/utils";

export class TimbroCheckoutDialog extends Component {
    static template = "pos_timbro.CheckoutDialog";
    static components = { Dialog };
    static props = {
        close: Function,
        initialProjection: Object,
        onCancel: Function,
        onPrint: Function,
        onRefresh: Function,
    };

    setup() {
        this.state = useState({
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
        return !this.state.busy && !["applied", "canceled", "expired"].includes(
            this.state.projection.state
        );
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
                error?.data?.message || error?.message || "No se pudo actualizar el pago";
        } finally {
            this.state.busy = false;
        }
    }
}
