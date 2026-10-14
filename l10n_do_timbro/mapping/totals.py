# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

# `_lt` only marks text for extraction; the Odoo layer translates it with `env._` (see `mapping_error_text`).
# pylint: disable=prefer-env-translation

"""The amounts Timbro computes for a document, and the unit prices it can carry."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import NamedTuple

from .errors import MappingError, _lt
from .values import document_type, fiscal_line, money, payment_allocations, snapshot_money

ITBIS_RATES = {"1": Decimal("0.18"), "2": Decimal("0.16")}
ADDITIONAL_TAX_RATES = {
    "001": Decimal("0.10"),
    "002": Decimal("0.02"),
    "003": Decimal("0.16"),
    "004": Decimal("0.10"),
    "005": Decimal("0.17"),
}
TOTALS_CHECKED_DOCUMENT_TYPES = frozenset({"31", "32", "33", "34", "44", "45", "46"})
# A sale the customer has already paid is held for review with these problems instead of refused.
HELD_FOR_REVIEW_ERROR_CODES = frozenset(
    {"fiscal_totals_mismatch", "payment_allocation_total_mismatch", "unit_price_precision_unsupported"}
)


def discounted_unit_price(price_unit, discount) -> tuple[Decimal, Decimal]:
    """Return a line's unit price after its discount: rounded to the four decimals the DGII allows, and exact.

    Timbro multiplies quantity by the unit price without rounding, so a price that
    needs more than four decimals cannot be sent as is. A snapshot carries both values
    so that a paid sale can still build its held request from the rounded price.
    """
    exact = Decimal(str(price_unit)) * (Decimal("1") - Decimal(str(discount or 0)) / Decimal("100"))
    return exact.quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP), exact


def _unit_price_precision_error(description, exact_price: Decimal) -> MappingError:
    return MappingError(
        "unit_price_precision_unsupported",
        _lt("The price of “%(description)s” with its discount (%(price)s) needs more than four decimals per unit"),
        _lt("The DGII allows four decimals per unit. Adjust the line's price or discount and try again."),
        description=description,
        price=format(exact_price.normalize(), "f"),
    )


def exact_unit_price(price_unit, discount, description) -> Decimal:
    """Return the discounted unit price, refusing one that needs more than four decimals."""
    quantized, exact = discounted_unit_price(price_unit, discount)
    if quantized != exact:
        raise _unit_price_precision_error(description, exact)
    return quantized


def net_unit_price_from_total(total_excluded, quantity, currency_rounding) -> Decimal:
    """Quantize the net unit price of a price-included purchase line without changing its line total.

    Purchase documents cannot carry tax-included prices, so a purchase line whose
    price includes its tax is sent net.
    """
    total = Decimal(str(total_excluded))
    quantity = Decimal(str(quantity))
    currency_quantum = Decimal(str(currency_rounding))
    unit_price = (total / quantity).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    def round_to_quantum(amount: Decimal, quantum: Decimal) -> Decimal:
        return (amount / quantum).quantize(Decimal("1"), rounding=ROUND_HALF_UP) * quantum

    reconstructed_total = unit_price * quantity
    if round_to_quantum(reconstructed_total, currency_quantum) != round_to_quantum(
        total, currency_quantum
    ) or round_to_quantum(reconstructed_total, Decimal("0.01")) != round_to_quantum(total, Decimal("0.01")):
        raise MappingError(
            "net_unit_price_unrepresentable",
            _lt("The net base cannot be represented with four decimals per unit without changing the total"),
            _lt("Use a quantity and a price that reconcile when the unit price is rounded to four decimals"),
        )
    return unit_price


def allocate_cumulatively(total: Decimal, weights: list) -> list[Decimal]:
    """Split a cent total across weights so each running sum rounds once, like Timbro's line ITBIS."""
    weights = [Decimal(str(weight)) for weight in weights]
    weight_total = sum(weights, Decimal("0"))
    allocated = Decimal("0")
    cumulative = Decimal("0")
    result = []
    for weight in weights:
        cumulative += weight
        target = money(total * cumulative / weight_total) if weight_total else Decimal("0")
        result.append(target - allocated)
        allocated = target
    return result


class FiscalTotals(NamedTuple):
    """The amounts Timbro computes for a document, in the document currency with two decimals."""

    base: Decimal
    itbis: Decimal
    additional: Decimal

    @property
    def tax(self) -> Decimal:
        return self.itbis + self.additional

    @property
    def total(self) -> Decimal:
        return self.base + self.tax


class CurrencyFiscalTotals(NamedTuple):
    """Fiscal amounts in the pricing currency and their DOP projection."""

    pricing: FiscalTotals
    fiscal: FiscalTotals


def _round_cents(amount: Fraction) -> Decimal:
    """Round an exact amount to cents, half away from zero (DGII Informe Técnico, section 13)."""
    cents = (abs(amount) * 100 + Fraction(1, 2)) // 1
    return Decimal(cents if amount >= 0 else -cents).scaleb(-2)


# Timbro ADR 0019 fixes this rule; tests/fixtures/itbis-vectors.json pins it.
def fiscal_totals(lines: list[dict]) -> FiscalTotals:
    """Return the amounts Timbro computes: one rounding per tax group, from exact line amounts.

    Lines are grouped by tax treatment, rate, and price inclusion. A group whose
    prices exclude ITBIS has its base rounded once and its ITBIS rounded once from the
    exact sum. A group whose prices include ITBIS rounds its total once and takes the
    ITBIS from that exact sum, so the base is the total minus the ITBIS. This is the
    result of Odoo's "Round per Tax" method. Additional taxes are rounded once per
    code on the exact base of every line that carries them, which is the price
    without ITBIS. Non-billable lines stay outside.
    """
    groups: dict[tuple[str, bool], Fraction] = {}
    additional_bases: dict[str, Fraction] = {}
    for line in lines:
        indicator = line["billing_indicator"]
        if indicator == "0":
            continue
        amount = Fraction(Decimal(line["quantity"]) * Decimal(line["unit_price"]))
        rate = ITBIS_RATES.get(indicator)
        included = rate is not None and bool(line.get("tax_included"))
        groups[indicator, included] = groups.get((indicator, included), Fraction(0)) + amount
        base = amount / (1 + Fraction(rate)) if included else amount
        for code in line.get("additional_tax_codes", []):
            additional_bases[code] = additional_bases.get(code, Fraction(0)) + base
    base_total = itbis = additional = Decimal("0")
    for (indicator, included), amount in groups.items():
        rate = ITBIS_RATES.get(indicator)
        if rate is None:
            base_total += _round_cents(amount)
            continue
        rate = Fraction(rate)
        if included:
            tax = _round_cents(amount * rate / (1 + rate))
            base_total += _round_cents(amount) - tax
        else:
            tax = _round_cents(amount * rate)
            base_total += _round_cents(amount)
        itbis += tax
    for code, base in additional_bases.items():
        additional += _round_cents(base * Fraction(ADDITIONAL_TAX_RATES[code]))
    return FiscalTotals(base_total, itbis, additional)


def currency_fiscal_totals(lines: list[dict], rate: Decimal) -> CurrencyFiscalTotals:
    """Compute exact per-group totals in the pricing currency and in DOP."""
    if any(line["billing_indicator"] == "0" or line.get("additional_tax_codes") for line in lines):
        raise MappingError(
            "currency_not_supported_for_fiscal_document",
            _lt("This foreign-currency document has a line Timbro cannot calculate in another currency"),
            _lt("Remove non-billable lines and additional taxes from this foreign-currency document."),
        )
    pricing = fiscal_totals(lines)
    dop_lines = [{**line, "unit_price": str(Decimal(line["unit_price"]) * rate)} for line in lines]
    return CurrencyFiscalTotals(pricing, fiscal_totals(dop_lines))


def snapshot_fiscal_totals(snapshot: dict) -> FiscalTotals:
    """Return the amounts Timbro computes from the snapshot's lines."""
    code = document_type(snapshot)
    return fiscal_totals([fiscal_line(entry, document_type=code) for entry in snapshot.get("lines", [])])


def check_unit_price_precision(snapshot: dict) -> None:
    """Raise when a line's discounted unit price needs more than the four decimals Timbro accepts."""
    for line in snapshot.get("lines", []):
        exact = line.get("exact_unit_price")
        if exact is not None and Decimal(str(exact)) != Decimal(str(line["unit_price"])):
            raise _unit_price_precision_error(line.get("description"), Decimal(str(exact)))


def check_fiscal_totals(snapshot: dict) -> None:
    """Raise unless Timbro computes the snapshot's tax and total from its lines.

    Timbro rounds once per tax group. Odoo's "Round per Tax" method rounds the
    untaxed amount, or the total when every tax is price-included, once per document,
    so the two agree when the document has one group or when each group's line
    amounts are whole cents. A document with several groups whose line amounts have
    fractions of a cent can differ from Odoo by one cent in the total, and it is
    blocked. A company that rounds per line differs more often.
    """
    check_unit_price_precision(snapshot)
    if snapshot.get("currency", "DOP") != "DOP":
        return
    totals = snapshot_fiscal_totals(snapshot)
    expected = (snapshot_money(snapshot.get("amount_tax")), snapshot_money(snapshot.get("amount_total")))
    if (totals.tax, totals.total) != expected:
        if snapshot.get("tax_rounding_method") == "round_per_line":
            action = _lt(
                "This company rounds tax on each line, and Timbro rounds once per tax, like the “Round per Tax” "
                "method, which is Odoo's default. Change it in Invoicing › Configuration › Settings, under "
                "“Rounding Method”, choose “Round per Tax”, and try again."
            )
        else:
            action = _lt(
                "Odoo rounds once per document and Timbro once per tax, so a sale with several taxes and line "
                "amounts with fractions of a cent can differ by one cent. Adjust the quantity or the price so "
                "that each tax amount is a whole number of cents, or split the sale, and try again."
            )
        raise MappingError(
            "fiscal_totals_mismatch",
            _lt(
                "Timbro would compute taxes of %(tax)s and a total of %(total)s, but the invoice has taxes of "
                "%(invoice_tax)s and a total of %(invoice_total)s"
            ),
            action,
            tax=totals.tax,
            total=totals.total,
            invoice_tax=expected[0],
            invoice_total=expected[1],
        )
    allocations = payment_allocations(snapshot) if document_type(snapshot) != "34" else []
    if allocations and sum((allocation["amount"] for allocation in allocations), Decimal("0")) != totals.total:
        raise MappingError(
            "payment_allocation_total_mismatch",
            _lt("The payments do not add up to the document total (%(total)s)"),
            _lt("Correct the invoice payments and try again."),
            total=totals.total,
        )
