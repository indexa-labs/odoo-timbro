# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""The amounts Timbro computes for a document, and the unit prices it can carry."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from typing import NamedTuple

from .errors import MappingError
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
        f"El precio de «{description}» con su descuento ({format(exact_price.normalize(), 'f')}) "
        "necesita más de cuatro decimales por unidad",
        "La DGII admite cuatro decimales por unidad. Ajusta el precio o el descuento de la línea e inténtalo otra vez.",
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
            "La base neta no se puede representar con cuatro decimales por unidad sin alterar el total",
            "Usa una cantidad y un precio que concilien al redondear el precio unitario a cuatro decimales",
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
            action = (
                "Esta empresa redondea el impuesto en cada línea y Timbro lo redondea una sola vez por impuesto, "
                "como el método «Redondeo por impuesto», el predeterminado de Odoo. "
                "Cámbialo en Facturación › Configuración › Ajustes, en «Método de redondeo», "
                "elige «Redondeo por impuesto» e inténtalo otra vez."
            )
        else:
            action = (
                "Odoo redondea una sola vez por documento y Timbro una sola vez por impuesto, así que una venta "
                "con varios impuestos e importes de línea con fracciones de centavo puede diferir un centavo. "
                "Ajusta la cantidad o el precio para que el importe de cada impuesto sea de centavos exactos, "
                "o divide la venta, e inténtalo otra vez."
            )
        raise MappingError(
            "fiscal_totals_mismatch",
            f"Timbro calcularía impuestos de {totals.tax} y un total de {totals.total}, "
            f"pero la factura tiene impuestos de {expected[0]} y un total de {expected[1]}",
            action,
        )
    allocations = payment_allocations(snapshot) if document_type(snapshot) != "34" else []
    if allocations and sum((allocation["amount"] for allocation in allocations), Decimal("0")) != totals.total:
        raise MappingError(
            "payment_allocation_total_mismatch",
            f"Los pagos no suman el total del comprobante ({totals.total})",
            "Corrige los pagos de la factura e inténtalo otra vez.",
        )
