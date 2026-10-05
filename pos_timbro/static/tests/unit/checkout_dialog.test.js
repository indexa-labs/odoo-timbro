import { expect, test } from "@odoo/hoot";
import { TimbroCheckoutDialog } from "@pos_timbro/js/checkout_dialog";

const { get: canRefresh } = Object.getOwnPropertyDescriptor(TimbroCheckoutDialog.prototype, "canRefresh");

function refreshOffered(state, { busy = false } = {}) {
    return canRefresh.call({ state: { busy, projection: { state } } });
}

test("a refused Checkout attempt offers no refresh", () => {
    expect(refreshOffered("refused")).toBe(false);
});

test("every terminal attempt state hides the refresh", () => {
    for (const state of ["succeeded", "canceled", "expired", "declined", "refused", "blocked"]) {
        expect(refreshOffered(state)).toBe(false, { message: state });
    }
});

test("an attempt that can still change offers a refresh unless busy", () => {
    for (const state of ["reserved", "creating", "collecting", "reconciling", "releasing", "failed"]) {
        expect(refreshOffered(state)).toBe(true, { message: state });
    }
    expect(refreshOffered("collecting", { busy: true })).toBe(false);
});
