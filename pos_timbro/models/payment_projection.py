# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Pure projection of commercial tenders into the optional DGII payment table."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation


class PaymentProjectionError(ValueError):
    """Persisted payment evidence cannot be represented safely."""


def reconciled_fiscal_payment_allocations(entries: list[dict], fiscal_total) -> list[dict]:
    """Group exact payment facts, netting change, and omit the table when commercial money differs.

    Negative entries are change returned in that DGII method. Checkout may
    collect non-billable money and voluntary tips that are outside the fiscal
    document total. Without an allocation-level attribution for those
    amounts, reducing any payer or method would invent a fact. The DGII table is
    optional, so retain the evidence in Odoo and omit the table in that case.
    """
    if not entries:
        return []
    try:
        target = Decimal(str(fiscal_total)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError) as exc:
        raise PaymentProjectionError("The fiscal total is not an exact decimal") from exc
    if target < 0:
        raise PaymentProjectionError("The fiscal total cannot be negative")

    grouped: dict[str, Decimal] = {}
    for entry in entries:
        method = str(entry.get("method") or "")
        if method not in {str(code) for code in range(1, 9)}:
            raise PaymentProjectionError("The payment method is not a DGII code from 1 through 8")
        try:
            amount = Decimal(str(entry.get("amount")))
        except (InvalidOperation, ValueError) as exc:
            raise PaymentProjectionError("A payment amount is not an exact decimal") from exc
        if not amount.is_finite() or amount.as_tuple().exponent < -2:
            raise PaymentProjectionError("Payment amounts must have at most two decimals")
        grouped[method] = grouped.get(method, Decimal("0")) + amount

    if any(amount < 0 for amount in grouped.values()):
        return []
    grouped = {method: amount for method, amount in grouped.items() if amount}

    if len(grouped) > 7:
        raise PaymentProjectionError("The fiscal payment table has more than seven DGII methods")
    if sum(grouped.values(), Decimal("0")).quantize(Decimal("0.01")) != target:
        return []
    return [
        {"method": method, "amount": format(amount.quantize(Decimal("0.01")), "f")}
        for method, amount in sorted(grouped.items())
    ]
