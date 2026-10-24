import { patch } from "@web/core/utils/patch";
import { rpc } from "@web/core/network/rpc";
import { delay } from "@web/core/utils/concurrency";
import { ConfirmationPage } from "@pos_self_order/app/pages/confirmation_page/confirmation_page";

// The register waits as long for the DGII to accept a sale before it prints the ticket.
const ACCEPTANCE_WAIT_MS = 20000;
// Timbro is still working on these: "verifying" (fiscal_unknown) settles without anyone acting.
const IN_PROGRESS_FISCAL_STATES = new Set(["fiscal_pending", "fiscal_unknown"]);

patch(ConfirmationPage.prototype, {
    /** Print an E-series sale as its factura once the DGII accepts it, or as a plain ticket after the wait. */
    async beforePrintOrder() {
        const order = this.confirmedOrder;
        const deadline = Date.now() + ACCEPTANCE_WAIT_MS;
        while (
            this.selfOrder.config.self_ordering_mode === "kiosk" &&
            order?.state === "paid" &&
            IN_PROGRESS_FISCAL_STATES.has(order.timbro_fiscal_state) &&
            Date.now() < deadline
        ) {
            await delay(1000);
            let data;
            try {
                data = await rpc(`/pos-self-order/get-order/${order.id}`, {
                    access_token: this.selfOrder.access_token,
                    order_access_token: order.access_token,
                });
            } catch {
                break;
            }
            const [fresh] = data["pos.order"];
            order.update({
                timbro_fiscal_state: fresh.timbro_fiscal_state,
                timbro_receipt_identity: fresh.timbro_receipt_identity,
            });
        }
        return super.beforePrintOrder(...arguments);
    },
});
