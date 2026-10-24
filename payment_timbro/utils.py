# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""How Odoo writes an amount for Checkout, so a payment is created and verified with the same string."""


def timbro_amount(currency, amount) -> str:
    """Format an Odoo amount as the exact decimal Checkout expects in `currency`."""
    return f"{currency.round(amount):.{currency.decimal_places}f}"


def timbro_money(currency, amount) -> dict:
    return {"currency": currency.name, "value": timbro_amount(currency, amount)}
