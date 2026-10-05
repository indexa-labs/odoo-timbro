// No imports: the register and the shared vector test (tests/js) load this file as is.

export const ITBIS_RATES = { itbis_18: 0.18, itbis_16: 0.16 };
const ADDITIONAL_TAX_RATES = { "001": 0.1, "002": 0.02, "003": 0.16, "004": 0.1, "005": 0.17 };

/** A number as an exact decimal, the way Python's `Decimal(str(value))` reads the connector's amounts. */
function decimalUnits(value) {
    let text = String(Number(value || 0));
    if (/e/i.test(text)) {
        text = Number(value).toFixed(12);
    }
    const [whole, fraction = ""] = text.split(".");
    return { units: BigInt(whole + fraction), scale: fraction.length };
}

/**
 * Whether the unit price after the line's percent discount fits the four decimals the DGII allows per
 * unit. Timbro multiplies quantity by that price without rounding, so the connector refuses any other
 * price. The check is exact: it never goes through floating-point multiplication.
 */
export function hasExactUnitPrice(priceUnit, discountPercent) {
    const price = decimalUnits(priceUnit);
    const discount = decimalUnits(discountPercent);
    const hundred = 100n * 10n ** BigInt(discount.scale);
    const numerator = price.units * (hundred - discount.units) * 10n ** 4n;
    const denominator = 10n ** BigInt(price.scale) * hundred;
    return numerator % denominator === 0n;
}

/**
 * Timbro's totals: lines are grouped by tax treatment and price inclusion, and each
 * group is rounded once from the exact line amounts, which is what Odoo does when the
 * company rounds per tax. A group whose prices include ITBIS rounds its total once and
 * takes the ITBIS from that exact sum. Additional taxes are rounded once per code on
 * the exact base of the lines that carry them, which is the price without ITBIS.
 * Timbro ADR 0019 fixes this rule; tests/fixtures/itbis-vectors.json pins it.
 */
export function timbroFiscalTotals(lines, round) {
    const groups = {};
    const additionalBases = {};
    for (const line of lines) {
        const key = `${line.treatment}:${line.included}`;
        const group = groups[key] || { treatment: line.treatment, included: line.included, amount: 0 };
        group.amount += line.amount;
        groups[key] = group;
        for (const code of line.codes) {
            additionalBases[code] = (additionalBases[code] || 0) + line.base;
        }
    }
    let billable = 0;
    let tax = 0;
    for (const { treatment, included, amount } of Object.values(groups)) {
        const rate = ITBIS_RATES[treatment];
        if (!rate) {
            billable += round(amount);
        } else if (included) {
            const itbis = round((amount * rate) / (1 + rate));
            billable += round(amount) - itbis;
            tax += itbis;
        } else {
            billable += round(amount);
            tax += round(amount * rate);
        }
    }
    for (const [code, base] of Object.entries(additionalBases)) {
        tax += round(base * ADDITIONAL_TAX_RATES[code]);
    }
    return { tax, total: billable + tax };
}
