import { patch } from "@web/core/utils/patch";
import { GeneratePrinterData } from "@point_of_sale/app/utils/printer/generate_printer_data";

// The self-order kiosk loads this file too, so it imports only what the kiosk's bundle has.
patch(GeneratePrinterData.prototype, {
    generateReceiptData() {
        const data = super.generateReceiptData(...arguments);
        data.extra_data.timbro_fiscal_status = this.timbroFiscalStatus();
        const identity = this.order.timbro_receipt_identity;
        if (identity) {
            data.extra_data.timbro_identity = identity;
            data.image.timbro_verification_qr = this.generateQrCode(identity.url);
            data.conditions.use_self_invoicing = false;
            if (identity.buyer_name) {
                // The fiscal header names the buyer as the e-CF does.
                data.partner = false;
            }
            for (const line of data.lines) {
                if (identity.exempt_lines.includes(line.uuid)) {
                    line.product_data = {
                        ...line.product_data,
                        display_name: `E ${line.product_data.display_name}`,
                    };
                }
            }
        }
        return data;
    },
    timbroFiscalStatus() {
        if (this.order.l10n_do_pos_fiscal_family !== "e" || !this.order.finalized) {
            return false;
        }
        return this.order.timbro_fiscal_state || "fiscal_pending";
    },
});
