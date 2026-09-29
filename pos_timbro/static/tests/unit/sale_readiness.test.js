import { expect, test } from "@odoo/hoot";
import { PosStore } from "@point_of_sale/app/services/pos_store";
import { patchTranslations } from "@web/../tests/web_test_helpers";

test("a new collection stops when Odoo cannot confirm readiness", async () => {
    patchTranslations();
    const dialogs = [];
    const store = {
        config: { id: 7, timbro_enabled: true },
        data: {
            async call(model, method, args) {
                expect.step("readiness requested");
                expect(model).toBe("pos.config");
                expect(method).toBe("check_timbro_sale_readiness");
                expect(args).toEqual([[7], "32"]);
                throw new Error("Connection lost");
            },
        },
        dialog: { add: (component, props) => dialogs.push(props) },
    };
    const order = { timbro_document_code: "32", isTimbroCheckoutLocked: () => false };

    expect(await PosStore.prototype.checkTimbroSaleReadiness.call(store, order)).toBe(false);
    expect(dialogs).toHaveLength(1);
    expect(String(dialogs[0].body)).toBe("Connect to Odoo to check invoicing before collecting payment");
    expect.verifySteps(["readiness requested"]);
});

test("an existing Checkout collection resumes without a new readiness request", async () => {
    const store = {
        config: { timbro_enabled: true },
        data: {
            async call() {
                expect.step("unexpected readiness request");
                throw new Error("Connection lost");
            },
        },
        dialog: { add: () => expect.step("unexpected refusal") },
    };
    const order = { isTimbroCheckoutLocked: () => true };

    expect(await PosStore.prototype.checkTimbroSaleReadiness.call(store, order)).toBe(true);
    expect.verifySteps([]);
});
