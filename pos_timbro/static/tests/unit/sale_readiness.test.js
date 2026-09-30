import { expect, test } from "@odoo/hoot";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { PosOrder } from "@point_of_sale/app/models/pos_order";
import { PosPayment } from "@point_of_sale/app/models/pos_payment";
import { PaymentScreen } from "@point_of_sale/app/screens/payment_screen/payment_screen";
import { patchTranslations } from "@web/../tests/web_test_helpers";

test("a new collection stops when Odoo cannot confirm readiness", async () => {
    patchTranslations();
    const dialogs = [];
    const store = {
        config: { id: 7 },
        session: { id: 19, l10n_do_pos_fiscal_family: "e" },
        data: {
            async call(model, method, args) {
                expect.step("readiness requested");
                expect(model).toBe("pos.config");
                expect(method).toBe("check_timbro_sale_readiness");
                expect(args).toEqual([[7], "32", 19]);
                throw new Error("Connection lost");
            },
        },
        dialog: { add: (component, props) => dialogs.push(props) },
    };
    const order = {
        l10n_do_pos_fiscal_family: "e",
        timbro_document_code: "32",
        isTimbroCheckoutLocked: () => false,
    };

    expect(await PosStore.prototype.checkTimbroSaleReadiness.call(store, order)).toBe(false);
    expect(dialogs).toHaveLength(1);
    expect(String(dialogs[0].body)).toBe("Connect to Odoo to check invoicing before collecting payment");
    expect.verifySteps(["readiness requested"]);
});

test("an existing Checkout collection resumes without a new readiness request", async () => {
    const store = {
        config: {},
        session: { id: 19, l10n_do_pos_fiscal_family: "e" },
        data: {
            async call() {
                expect.step("unexpected readiness request");
                throw new Error("Connection lost");
            },
        },
        dialog: { add: () => expect.step("unexpected refusal") },
    };
    const order = { l10n_do_pos_fiscal_family: "e", isTimbroCheckoutLocked: () => true };

    expect(await PosStore.prototype.checkTimbroSaleReadiness.call(store, order)).toBe(true);
    expect.verifySteps([]);
});

test("a B-series order does not call the E-series readiness service", async () => {
    const store = {
        config: { id: 7 },
        data: {
            async call() {
                expect.step("unexpected E-series readiness request");
            },
        },
        dialog: { add: () => expect.step("unexpected readiness dialog") },
    };

    expect(
        await PosStore.prototype.checkTimbroSaleReadiness.call(store, {
            l10n_do_pos_fiscal_family: "b",
            isTimbroCheckoutLocked: () => false,
        })
    ).toBe(true);
    expect.verifySteps([]);
});

test("a confirmed terminal payment can reopen payment completion after readiness changes", async () => {
    const order = Object.assign(Object.create(PosOrder.prototype), {
        payment_ids: [Object.assign(Object.create(PosPayment.prototype), { payment_status: "done" })],
        canPay: () => true,
    });
    const store = {
        getOrder: () => order,
        checkTimbroSaleReadiness: () => expect.step("unexpected readiness request"),
        navigate: (screen) => expect.step(screen),
    };

    expect(order.hasTimbroCapturedPayment).toBe(true);
    await PosStore.prototype.pay.call(store);
    expect.verifySteps(["PaymentScreen"]);
});

test("an uncertain terminal request can reopen recovery after readiness changes", async () => {
    const order = Object.assign(Object.create(PosOrder.prototype), {
        payment_ids: [Object.assign(Object.create(PosPayment.prototype), { payment_status: "retry" })],
        canPay: () => true,
    });
    const store = {
        getOrder: () => order,
        checkTimbroSaleReadiness: () => expect.step("unexpected readiness request"),
        navigate: (screen) => expect.step(screen),
    };

    expect(order.hasTimbroCapturedPayment).toBe(false);
    await PosStore.prototype.pay.call(store);
    expect.verifySteps(["PaymentScreen"]);
});

test("a captured partial payment does not admit another tender when readiness is lost", async () => {
    const order = Object.assign(Object.create(PosOrder.prototype), {
        payment_ids: [Object.assign(Object.create(PosPayment.prototype), { payment_status: "done", amount: 10 })],
    });
    const screen = {
        currentOrder: order,
        pos: {
            async checkTimbroSaleReadiness(checkedOrder) {
                expect(checkedOrder).toBe(order);
                expect.step("new tender refused");
                return false;
            },
        },
    };

    expect(await PaymentScreen.prototype.addNewPaymentLine.call(screen, {})).toBe(false);
    expect(order.payment_ids).toHaveLength(1);
    expect.verifySteps(["new tender refused"]);
});
