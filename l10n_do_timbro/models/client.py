# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

# `_lt` only marks text for extraction; the Odoo layer translates it with `env._` (see `mapping_error_text`).
# pylint: disable=prefer-env-translation

"""Odoo's connection to the Timbro API: the Invoices SDK bound to a company's API key."""

from __future__ import annotations

import ast
import logging
import os
import re
import threading
from pathlib import Path

import httpx
from odoo.tools import config
from timbro_invoices import (
    APIError,
    AuthenticationError,
    PermissionDeniedError,
    RateLimitError,
    TimbroError,
    TimbroInvoices,
)

from ..mapping.errors import Source, _lt, render

_logger = logging.getLogger(__name__)

_MANIFEST = ast.literal_eval((Path(__file__).parents[1] / "__manifest__.py").read_text())
APPLICATION = f"odoo-l10n_do_timbro/{_MANIFEST['version']}"
# Each connect, write, read, and pool wait gets 10 seconds, as in pos_timbro. Files are downloaded only
# once Timbro reports them ready, and a read timeout bounds the gap between bytes rather than the whole
# body, so a fiscal PDF or XML fits. Three SDK attempts stay inside Odoo's 120-second request limit.
REQUEST_TIMEOUT_SECONDS = 10

# An API key is its mode prefix followed by unpadded URL-safe base64; the contract promises no length.
API_KEY_PATTERN = re.compile(r"sk_(test|live)_[A-Za-z0-9_-]+")

_http_client: httpx.Client | None = None
_http_client_lock = threading.Lock()


def _forget_http_client() -> None:
    global _http_client
    _http_client = None


# Odoo forks its workers; a child must never write to sockets its parent opened.
os.register_at_fork(after_in_child=_forget_http_client)


def shared_http_client() -> httpx.Client:
    """One connection pool per process, because Odoo builds a client for every operation."""
    global _http_client
    with _http_client_lock:
        if _http_client is None:
            _http_client = httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS)
        return _http_client


def base_url() -> str | None:
    """The Timbro API origin, or None for the SDK's production default; staging sets `timbro_base_url`."""
    return config.get("timbro_base_url") or None


def api_key_mode(api_key) -> str | None:
    """Return "test" or "live" for a complete API key, or None for anything else."""
    match = API_KEY_PATTERN.fullmatch(api_key) if isinstance(api_key, str) else None
    return match[1] if match else None


class TimbroRefusal(TimbroError):
    """A Timbro answer or connection state that Odoo refuses to act on.

    `message` and `action` are templates filled by `params`; `describe_error` translates them.
    """

    def __init__(self, code: str, message: str, *, action: str, retryable: bool = False, params: dict | None = None):
        self.params = params or {}
        super().__init__(render(message, self.params), code=code, retryable=retryable)
        self.template = message
        self.action = action

    def __str__(self) -> str:
        return self.message


def localized_text(env, template: str, params: dict) -> str:
    """Translate a template and its marked parameters, then fill it in."""
    values = {
        key: env._(value, **value.params) if isinstance(value, Source) else value for key, value in params.items()
    }
    return env._(template, **values)


def mapping_error_text(error, env) -> tuple[str, str]:
    """Return the translated message and next action of a `MappingError`."""
    return localized_text(env, error.message, error.params), localized_text(env, error.action, error.params)


def recoverable(error: TimbroError) -> bool:
    """True when the same work may succeed later: Odoo retries it instead of blocking it."""
    return error.retryable or error.outcome_unknown


def describe_error(error: TimbroError, env) -> tuple[str, str]:
    """Return the message and next action for an SDK error, keyed by its code and class.

    The SDK's own text is English and goes only to the server log; see `error_text`.
    """
    if isinstance(error, TimbroRefusal):
        return localized_text(env, error.template, error.params), localized_text(env, error.action, error.params)
    message, action = _error_copy(error, env)
    if error.request_id:
        action = env._("%(action)s Support reference: %(request_id)s.", action=action, request_id=error.request_id)
    return message, action


def _error_copy(error: TimbroError, env) -> tuple[str, str]:
    retry = env._("We will try again automatically.")
    by_code = {
        "connection_failed": (
            env._("We could not reach Timbro"),
            env._("Check the Internet connection of the Odoo server. We will try again automatically."),
        ),
        "request_timed_out": (env._("Timbro took too long to respond"), retry),
        "outcome_unknown": (
            env._("We do not know whether Timbro received the request"),
            env._("Timbro may have received it. Odoo will look for it before sending it again."),
        ),
        "response_identity_mismatch": (
            env._("Timbro answered for a different resource than the one requested"),
            env._("Check it in Timbro before trying again."),
        ),
    }
    # A server failure after an earlier attempt reached Timbro keeps the server's code.
    copy = by_code.get("outcome_unknown" if error.outcome_unknown else error.code)
    if copy:
        return copy
    if isinstance(error, AuthenticationError):
        return (
            env._("Timbro does not recognize the API key"),
            env._("Paste a current API key in Invoicing › Configuration › Settings."),
        )
    if isinstance(error, PermissionDeniedError):
        return (
            env._("The API key does not have permission for this operation"),
            env._("Create an API key in Timbro with access to Invoices and Payments and paste it in Settings."),
        )
    if isinstance(error, RateLimitError):
        return env._("Timbro received too many requests"), retry
    if isinstance(error, APIError) and not error.retryable:
        paths = ", ".join(problem["path"] for problem in error.problems if problem.get("path"))
        if paths:
            return (
                env._("Timbro rejected these fields (%(code)s): %(paths)s", code=error.code, paths=paths),
                env._("Correct them and try again."),
            )
        return (
            env._("Timbro rejected the request (%(code)s)", code=error.code),
            env._("Check it in Timbro before trying again; if it keeps happening, contact us."),
        )
    return (
        env._("Timbro could not complete the request (%(code)s)", code=error.code),
        retry if recoverable(error) else env._("If it keeps happening, contact us."),
    )


def error_text(error: TimbroError, env) -> str:
    """The translated sentence Odoo shows or stores for an error; the SDK's own text goes to the server log."""
    if not isinstance(error, TimbroRefusal):
        _logger.warning("Timbro call failed: %s", error)
    message, action = describe_error(error, env)
    return env._("%(message)s. %(action)s", message=message, action=action)


class TimbroClient(TimbroInvoices):
    """The Invoices SDK on the shared connection pool, with Odoo's reference lookup."""

    def __init__(self, api_key: str, *, http_client: httpx.Client | None = None):
        options = {"base_url": base_url()} if base_url() else {}
        try:
            super().__init__(
                api_key, http_client=http_client or shared_http_client(), application=APPLICATION, **options
            )
        except ValueError as error:
            raise TimbroRefusal(
                "invalid_base_url",
                _lt("The Timbro API address must start with https://"),
                action=_lt("Fix timbro_base_url in the Odoo configuration file."),
            ) from error

    def find_invoice(self, invoice_reference: str) -> dict | None:
        invoices = self.invoices.list(invoice_reference=invoice_reference)["data"]
        if len(invoices) > 1:
            raise TimbroRefusal(
                "invoice_reference_response_invalid",
                _lt("Timbro sent an invoice lookup that Odoo does not recognize"),
                retryable=True,
                action=_lt("Try again; if it keeps happening, contact us."),
            )
        if invoices and invoices[0].get("invoiceReference") != invoice_reference:
            raise TimbroRefusal(
                "invoice_reference_response_invalid",
                _lt("The received invoice does not match the requested reference"),
                action=_lt("Check it in Timbro before trying again."),
            )
        return invoices[0] if invoices else None
