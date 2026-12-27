// Runs every shared ITBIS vector through the register's real totals function.
//
//   node --test tests/js/*.test.mjs
//
// The register mirrors the connector with floating-point amounts, as Odoo's own
// point of sale does, so a tie that Odoo itself resolves through its rounding
// epsilon is resolved by the same epsilon here.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";

import { ITBIS_RATES, timbroFiscalTotals } from "../../l10n_do_timbro_pos/static/src/js/fiscal_totals.js";

const { vectors } = JSON.parse(readFileSync(new URL("../fixtures/itbis-vectors.json", import.meta.url)));
const divergent = JSON.parse(
    readFileSync(new URL("../fixtures/itbis-vectors-odoo-divergent.json", import.meta.url))
).vectors;

/** `roundPrecision(value, 0.01)` of Odoo 20 (web/static/src/core/utils/numbers.js), HALF-UP. */
function round(value) {
    if (!value) {
        return 0;
    }
    const normalized = value * 100;
    const epsilon = Math.pow(2, Math.log2(Math.abs(normalized)) - 50);
    return Math.round(normalized + Math.sign(normalized) * epsilon) / 100;
}

/** Exact decimal arithmetic on strings, in units of 10^-10, so amounts are not float products. */
function exactAmount(line) {
    const units = (text) => {
        const [whole, fraction = ""] = text.split(".");
        return BigInt(whole + fraction.padEnd(10, "0").slice(0, 10));
    };
    const scale = 10n ** 10n;
    let amount = (units(line.quantity) * units(line.unitPrice)) / scale;
    if (line.discountPercent !== undefined) {
        amount = (amount * (100n * scale - units(line.discountPercent))) / (100n * scale);
    }
    if (line.discountAmount !== undefined) {
        amount -= units(line.discountAmount);
    }
    if (line.surchargeAmount !== undefined) {
        amount += units(line.surchargeAmount);
    }
    return Number(amount) / 1e10;
}

function registerLine(line) {
    const { kind, included } = line.tax;
    const rate = ITBIS_RATES[kind] || 0;
    const amount = exactAmount(line);
    const isIncluded = Boolean(rate && included);
    return {
        treatment: kind,
        included: isIncluded,
        amount,
        base: isIncluded ? amount / (1 + rate) : amount,
        codes: line.legalTip ? ["001"] : [],
    };
}

const cents = (text) => Math.round(Number(text) * 100);

test("the register totals match every shared vector", () => {
    assert.equal(vectors.length, 842);
    const mismatches = [];
    for (const vector of vectors) {
        const expected = vector.expected;
        const totals = timbroFiscalTotals(vector.input.lines.map(registerLine), round);
        const actual = { tax: Math.round(totals.tax * 100), total: Math.round(totals.total * 100) };
        const wanted = {
            tax: cents(expected.totalItbis) + cents(expected.legalTip || "0"),
            total: cents(expected.montoTotal),
        };
        if (actual.tax !== wanted.tax || actual.total !== wanted.total) {
            mismatches.push({ id: vector.id, actual, wanted });
        }
    }
    assert.deepEqual(mismatches, []);
});

test("the register totals differ from Odoo on every cross-group divergent vector, so the register blocks them", () => {
    assert.equal(divergent.length, 121);
    // One vector is a float half-cent that Odoo's own float arithmetic resolves the other way.
    // The register mirrors Odoo's floats and lets that sale through, and the connector, which is
    // exact, holds the paid order for review.
    const crossGroup = divergent.filter((vector) => vector.odoo.cause === "cross_group_rounding");
    assert.equal(crossGroup.length, 120);
    for (const vector of crossGroup) {
        const totals = timbroFiscalTotals(vector.input.lines.map(registerLine), round);
        const odoo = { tax: cents(vector.odoo.tax), total: cents(vector.odoo.total) };
        const actual = { tax: Math.round(totals.tax * 100), total: Math.round(totals.total * 100) };
        assert.notDeepEqual(actual, odoo, vector.id);
    }
});
