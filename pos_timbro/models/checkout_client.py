# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Build the Timbro Payments client and translate its errors for durable POS rows."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from timbro_payments import (
    APIError,
    AuthenticationError,
    PermissionDeniedError,
    RateLimitError,
    TimbroError,
    TimbroPayments,
)

MODULE_VERSION = ast.literal_eval((Path(__file__).parents[1] / "__manifest__.py").read_text())["version"]
APPLICATION = f"odoo-pos_timbro/{MODULE_VERSION}"
REFUSED_STATUSES = frozenset({400, 409, 422})
# A Gateway secret is its mode prefix followed by unpadded URL-safe base64; the contract promises no length.
SECRET_KEY_BODY = re.compile(r"[A-Za-z0-9_-]+")


def payments_client(api_key: str, base_url: str, *, http_client=None):
    """Return a client for one unit of work; use it as a context manager."""
    return TimbroPayments(
        api_key,
        base_url=base_url,
        timeout=10,
        max_retries=1,
        http_client=http_client,
        application=APPLICATION,
    )


def key_mode(api_key: str) -> str | bool:
    """Return "test" or "live" for a complete payments secret key, or False for anything else.

    The SDK reads the mode from the prefix alone, so a bare `sk_test_` would pass it.
    """
    try:
        mode = TimbroPayments(api_key).mode
    except ValueError:
        return False
    if not mode or not SECRET_KEY_BODY.fullmatch(api_key.removeprefix(f"sk_{mode}_")):
        return False
    return mode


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
            env._("Timbro no reconoce la clave de pagos de esta empresa."),
            env._("Pide a quien administra Odoo que pegue una clave de pagos vigente en Ajustes."),
        )
    if isinstance(error, PermissionDeniedError):
        return (
            env._("La clave de pagos no tiene permiso para esta operación."),
            env._("Pide a quien administra Odoo que use una clave de pagos con acceso a Pagos."),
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


def checkout_payment_reference(payment_uuid: str, attempt: int) -> str:
    """The Checkout payment reference of one send of a POS payment line; repeating it returns that payment."""
    return f"odoo-pos-{payment_uuid}-{attempt}"


def is_checkout_payment_reference(reference, payment_uuid: str) -> bool:
    """Whether `reference` belongs to any send of the POS payment line `payment_uuid`."""
    return isinstance(reference, str) and bool(
        re.fullmatch(rf"odoo-pos-{re.escape(payment_uuid)}-[1-9][0-9]*", reference)
    )


def checkout_amount(currency, amount) -> str:
    """Format an Odoo amount as the exact decimal Checkout expects in `currency`."""
    return f"{currency.round(amount):.{currency.decimal_places}f}"
