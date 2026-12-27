# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""How Odoo writes an amount for Checkout, so a payment is created and verified with the same string."""

from decimal import ROUND_HALF_UP, Decimal

ITBIS_TAX_CLASSIFICATIONS = frozenset({"itbis_18", "itbis_16"})
NON_ITBIS_TAX_CLASSIFICATIONS = frozenset(
    {
        "zero_rated",
        "exempt",
        "non_billable",
        "legal_tip",
        "special_regime_additional",
        "itbis_withholding",
        "isr_withholding",
        "itbis_withholding_professional",
        "isr_withholding_professional",
    }
)
ITBIS_TAX_GROUP_SUFFIXES = (
    "_tax_group_itbis_18",
    "_tax_group_itbis_16",
)
NON_ITBIS_TAX_GROUP_SUFFIXES = (
    "_tax_group_itbis_0",
    "_tax_group_itbis_tax_0",
    "_tax_group_tip",
    "_tax_group_isc",
    "_tax_group_isr",
    "_tax_group_ret",
    "_tax_group_other_tax",
    "_tax_group_itbis_retencion_30",
    "_tax_group_itbis_retencion_100",
    "_tax_group_isr_retencion_2",
    "_tax_group_isr_retencion_10",
    "_tax_group_isr_retencion_27",
)


def timbro_decimal(currency, amount) -> Decimal:
    """Quantize `amount` to `currency.decimal_places` using exact Decimal arithmetic (half up)."""
    quant = Decimal(1).scaleb(-currency.decimal_places)
    value = Decimal(str(amount)).quantize(quant, rounding=ROUND_HALF_UP)
    return Decimal(0).quantize(quant) if value == 0 else value


def timbro_amount(currency, amount) -> str:
    """Format an Odoo amount as the exact decimal Checkout expects in `currency`."""
    if isinstance(amount, Decimal):
        return f"{timbro_decimal(currency, amount):.{currency.decimal_places}f}"
    return f"{currency.round(amount):.{currency.decimal_places}f}"


def timbro_money(currency, amount) -> dict:
    return {"currency": currency.name, "value": timbro_amount(currency, amount)}


def timbro_tax_is_itbis(tax) -> bool | None:
    """Return True for an ITBIS tax, False for a known non-ITBIS tax, or None when unclassified."""
    if not tax:
        return None
    classification = getattr(tax, "l10n_do_tax_classification", False)
    if classification in ITBIS_TAX_CLASSIFICATIONS:
        return True
    if classification in NON_ITBIS_TAX_CLASSIFICATIONS:
        return False
    if classification:
        return None
    tax_group = getattr(tax, "tax_group_id", None)
    if tax_group:
        xmlid = ""
        get_ext = getattr(tax_group, "get_external_id", None)
        if callable(get_ext):
            xmlid = (get_ext().get(tax_group.id) or "") if getattr(tax_group, "id", None) else ""
        else:
            xmlid = getattr(tax_group, "xmlid", "") or ""
        if xmlid.endswith(ITBIS_TAX_GROUP_SUFFIXES):
            return True
        if xmlid.endswith(NON_ITBIS_TAX_GROUP_SUFFIXES):
            return False
    return None


def timbro_move_itbis(move, currency) -> Decimal | None:
    """Return exact ITBIS on an `account.move` from classified tax lines, or None if unprovable."""
    zero = timbro_decimal(currency, 0)
    lines = getattr(move, "line_ids", ())
    tax_lines = (
        lines.filtered(lambda line: line.display_type == "tax")
        if hasattr(lines, "filtered")
        else [line for line in lines if getattr(line, "display_type", None) == "tax"]
    )
    if not tax_lines:
        return zero if timbro_decimal(currency, move.amount_tax) == zero else None
    direction_sign = getattr(move, "direction_sign", 1)
    itbis = zero
    for tax_line in tax_lines:
        is_itbis = timbro_tax_is_itbis(getattr(tax_line, "tax_line_id", None))
        if is_itbis is None:
            return None
        if is_itbis:
            itbis += timbro_decimal(currency, direction_sign * tax_line.amount_currency)
    return itbis if itbis >= zero else None


def timbro_zero_refund_tax(client, currency, payment_id, *, source_tax=None) -> Decimal | None:
    """Return ``Decimal('0.00')`` when the source payment explicitly collected zero ITBIS, else ``None``."""
    zero = timbro_decimal(currency, 0)
    if source_tax is not None:
        source_tax = timbro_decimal(currency, source_tax)
    elif client is not None and payment_id:
        payment = client.payments.retrieve(payment_id)
        included = (payment.get("tax") or {}).get("includedAmount")
        if included is not None:
            source_tax = timbro_decimal(currency, included)
    return zero if source_tax == zero else None
