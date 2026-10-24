# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Translate Timbro Payments errors for the register and name the Checkout payments and refunds of POS lines."""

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
# Checkout keeps a refund in these statuses and never submits it again: it succeeded, or Timbro reviews it.
ACCEPTED_REFUND_STATUSES = frozenset({"succeeded", "operator_required"})


def is_refused(error: Exception) -> bool:
    """Timbro definitively refused the write, so repeating it cannot succeed."""
    return (
        isinstance(error, APIError)
        and error.status in REFUSED_STATUSES
        and not error.retryable
        and not error.outcome_unknown
    )


def describe_error(error: TimbroError, env) -> tuple[str, str]:
    """Return the translated message and next action for an SDK error, keyed by its code."""
    by_code = {
        "connection_failed": (
            env._("We could not reach Timbro."),
            env._("Check the Odoo server's connection. The payment will be checked again."),
        ),
        "request_timed_out": (
            env._("Timbro took too long to respond."),
            env._("The payment will be checked again."),
        ),
        "outcome_unknown": (
            env._("We do not know whether Timbro completed the request."),
            env._("Do not collect the payment again. It will be checked again with the same request."),
        ),
        "response_identity_mismatch": (
            env._("Timbro responded with a different payment than the one requested."),
            env._("Do not collect the payment again. It will be checked again."),
        ),
    }
    # A server failure after an earlier attempt reached Timbro keeps the server's code.
    copy = by_code.get("outcome_unknown" if error.outcome_unknown else error.code)
    if copy:
        return copy
    if isinstance(error, AuthenticationError):
        return (
            env._("Timbro no longer accepts this company's integration."),
            env._("Ask your Odoo administrator to connect Timbro again in Invoicing › Configuration › Settings."),
        )
    if isinstance(error, PermissionDeniedError):
        return (
            env._("The integration is not allowed to collect payments in this mode."),
            env._("Ask your Odoo administrator to turn on live mode for it in Timbro."),
        )
    if is_refused(error):
        return (
            env._("Timbro rejected the request (%(code)s).", code=error.code),
            env._("Fix the account and collect the payment again. This request will not be repeated."),
        )
    if isinstance(error, RateLimitError):
        return (
            env._("Timbro received too many requests."),
            env._("Wait a moment. The payment will be checked again."),
        )
    return (
        env._("Timbro could not complete the request (%(code)s).", code=error.code),
        env._("The payment will be checked again."),
    )


def checkout_payment_reference(session_id: int, payment_uuid: str, send_key: int) -> str:
    """The Checkout payment reference of one send of a POS payment line; repeating it returns that payment."""
    return f"odoo-pos-{session_id}-{payment_uuid}-{send_key}"


def is_checkout_payment_reference(reference, session_id: int, payment_uuid: str) -> bool:
    """Whether `reference` belongs to any send of the POS payment line `payment_uuid` in session `session_id`."""
    return isinstance(reference, str) and bool(
        re.fullmatch(rf"odoo-pos-{session_id}-{re.escape(payment_uuid)}-[1-9][0-9]*", reference)
    )


def checkout_payment_session_id(reference):
    """The POS session that sent the Checkout payment `reference`, or None for a payment no register sent."""
    match = isinstance(reference, str) and re.match(r"odoo-pos-([1-9][0-9]*)-", reference)
    return int(match[1]) if match else None


def checkout_refund_reference(payment_uuid: str) -> str:
    """The Checkout refund reference of a POS refund line; a line refunds once, so repeating it returns that refund."""
    return f"odoo-pos-refund-{payment_uuid}"
