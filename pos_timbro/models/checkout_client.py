# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Translate Timbro Payments errors for the register and name the Checkout payments of POS lines."""

from __future__ import annotations

import re

from timbro_payments import (
    APIError,
    AuthenticationError,
    PermissionDeniedError,
    RateLimitError,
    TimbroError,
)

REFUSED_STATUSES = frozenset({400, 409, 422})
# A QR payment waits ten minutes for the payer. The lifetime is part of the Checkout request identity, so it must
# not vary between sends of the same payment reference.
CHECKOUT_EXPIRES_AFTER_SECONDS = 600


def is_refused(error: Exception) -> bool:
    """Timbro definitively refused the write, so repeating it cannot succeed."""
    return (
        isinstance(error, APIError)
        and error.status in REFUSED_STATUSES
        and not error.retryable
        and not error.outcome_unknown
    )


def describe_error(error: TimbroError, env) -> tuple[str, str]:
    """Return the Spanish message and next action for an SDK error, keyed by its code."""
    by_code = {
        "connection_failed": (
            env._("No pudimos comunicarnos con Timbro."),
            env._("Revisa la conexión del servidor de Odoo; el cobro se revisará otra vez."),
        ),
        "request_timed_out": (
            env._("Timbro tardó demasiado en responder."),
            env._("El cobro se revisará otra vez."),
        ),
        "outcome_unknown": (
            env._("No sabemos si Timbro completó la solicitud."),
            env._("No cobres otra vez; el cobro se revisará otra vez con la misma solicitud."),
        ),
        "response_identity_mismatch": (
            env._("Timbro respondió por otro recurso distinto del solicitado."),
            env._("No cobres otra vez; el cobro se revisará otra vez."),
        ),
    }
    # A server failure after an earlier attempt reached Timbro keeps the server's code.
    copy = by_code.get("outcome_unknown" if error.outcome_unknown else error.code)
    if copy:
        return copy
    if isinstance(error, AuthenticationError):
        return (
            env._("Timbro no reconoce la clave de API de esta empresa."),
            env._("Pide a quien administra Odoo que pegue una clave de API vigente en Facturación › Ajustes."),
        )
    if isinstance(error, PermissionDeniedError):
        return (
            env._("La clave de API no tiene permiso para cobrar."),
            env._("Pide a quien administra Odoo que use una clave de API con acceso a Facturas y Pagos."),
        )
    if is_refused(error):
        return (
            env._("Timbro rechazó la solicitud (%(code)s).", code=error.code),
            env._("Corrige la cuenta y cobra otra vez; esta solicitud no se repetirá."),
        )
    if isinstance(error, RateLimitError):
        return (
            env._("Timbro recibió demasiadas solicitudes."),
            env._("Espera un momento; el cobro se revisará otra vez."),
        )
    return (
        env._("Timbro no pudo completar la solicitud (%(code)s).", code=error.code),
        env._("El cobro se revisará otra vez."),
    )


def checkout_payment_reference(payment_uuid: str, send_key: int) -> str:
    """The Checkout payment reference of one send of a POS payment line; repeating it returns that payment."""
    return f"odoo-pos-{payment_uuid}-{send_key}"


def is_checkout_payment_reference(reference, payment_uuid: str) -> bool:
    """Whether `reference` belongs to any send of the POS payment line `payment_uuid`."""
    return isinstance(reference, str) and bool(
        re.fullmatch(rf"odoo-pos-{re.escape(payment_uuid)}-[1-9][0-9]*", reference)
    )


def checkout_amount(currency, amount) -> str:
    """Format an Odoo amount as the exact decimal Checkout expects in `currency`."""
    return f"{currency.round(amount):.{currency.decimal_places}f}"
