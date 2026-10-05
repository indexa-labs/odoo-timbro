# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Odoo's connection to a Timbro Stamp origin: the Invoices SDK plus the Stamp routes outside its contract."""

from __future__ import annotations

import ast
import logging
import os
import threading
from pathlib import Path

import httpx
from timbro_invoices import (
    APIError,
    AuthenticationError,
    PermissionDeniedError,
    RateLimitError,
    TimbroError,
    TimbroInvoices,
)

_logger = logging.getLogger(__name__)

_MANIFEST = ast.literal_eval((Path(__file__).parents[1] / "__manifest__.py").read_text())
APPLICATION = f"odoo-l10n_do_timbro/{_MANIFEST['version']}"
# Each connect, write, read, and pool wait gets 10 seconds, as in pos_timbro. Files are downloaded only
# once Timbro reports them ready, and a read timeout bounds the gap between bytes rather than the whole
# body, so a fiscal PDF or XML fits. Three SDK attempts stay inside Odoo's 120-second request limit.
REQUEST_TIMEOUT_SECONDS = 10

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


class TimbroRefusal(TimbroError):
    """A Timbro answer or connection state that Odoo refuses to act on."""

    def __init__(self, code: str, message: str, *, action: str, retryable: bool = False):
        super().__init__(message, code=code, retryable=retryable)
        self.action = action

    def __str__(self) -> str:
        return self.message


def recoverable(error: TimbroError) -> bool:
    """True when the same work may succeed later: Odoo retries it instead of blocking it."""
    return error.retryable or error.outcome_unknown


def describe_error(error: TimbroError, env) -> tuple[str, str]:
    """Return the Spanish message and next action for an SDK error, keyed by its code and class.

    The SDK's own text is English and goes only to the server log; see `error_text`.
    """
    if isinstance(error, TimbroRefusal):
        return error.message, error.action
    message, action = _spanish_copy(error, env)
    if error.request_id:
        action = env._(
            "%(action)s Referencia para soporte: %(request_id)s.", action=action, request_id=error.request_id
        )
    return message, action


def _spanish_copy(error: TimbroError, env) -> tuple[str, str]:
    retry = env._("Lo intentaremos otra vez automáticamente.")
    by_code = {
        "connection_failed": (
            env._("No pudimos comunicarnos con Timbro"),
            env._("Revisa la conexión a Internet del servidor de Odoo; lo intentaremos otra vez automáticamente."),
        ),
        "request_timed_out": (env._("Timbro tardó demasiado en responder"), retry),
        "outcome_unknown": (
            env._("No sabemos si Timbro recibió la solicitud"),
            env._("Timbro pudo haberla recibido; Odoo la buscará antes de repetirla."),
        ),
        "response_identity_mismatch": (
            env._("Timbro respondió por un recurso distinto del solicitado"),
            env._("Revísalo en Timbro antes de intentarlo otra vez."),
        ),
    }
    # A server failure after an earlier attempt reached Timbro keeps the server's code.
    copy = by_code.get("outcome_unknown" if error.outcome_unknown else error.code)
    if copy:
        return copy
    if isinstance(error, AuthenticationError):
        return (
            env._("Timbro no reconoce la clave de facturación"),
            env._("Pega una clave de facturación vigente en Facturación › Configuración › Ajustes."),
        )
    if isinstance(error, PermissionDeniedError):
        return (
            env._("La clave de facturación no tiene permiso para esta operación"),
            env._("Revisa en Timbro que la clave de facturación tenga permiso para esta operación."),
        )
    if isinstance(error, RateLimitError):
        return env._("Timbro recibió demasiadas solicitudes"), retry
    if isinstance(error, APIError) and not error.retryable:
        paths = ", ".join(problem["path"] for problem in error.problems if problem.get("path"))
        if paths:
            return (
                env._("Timbro rechazó estos campos (%(code)s): %(paths)s", code=error.code, paths=paths),
                env._("Corrígelos e inténtalo otra vez."),
            )
        return (
            env._("Timbro rechazó la solicitud (%(code)s)", code=error.code),
            env._("Revísala en Timbro antes de intentarlo otra vez; si se repite, escríbenos."),
        )
    return (
        env._("Timbro no pudo completar la solicitud (%(code)s)", code=error.code),
        retry if recoverable(error) else env._("Si se repite, escríbenos."),
    )


def error_text(error: TimbroError, env) -> str:
    """The Spanish sentence Odoo shows or stores for an error; the SDK's English text goes to the server log."""
    if not isinstance(error, TimbroRefusal):
        _logger.warning("Timbro call failed: %s", error)
    message, action = describe_error(error, env)
    return env._("%(message)s. %(action)s", message=message, action=action)


class TimbroClient(TimbroInvoices):
    """The Invoices SDK bound to the configured Stamp origin, with Odoo's reference lookup."""

    def __init__(self, origin: str, api_key: str, *, http_client: httpx.Client | None = None):
        http_client = http_client or shared_http_client()
        try:
            super().__init__(api_key, base_url=origin, http_client=http_client, application=APPLICATION)
        except ValueError as error:
            raise TimbroRefusal(
                "invalid_origin",
                "La dirección del servicio de Timbro debe empezar con https://",
                action="Corrige l10n_do_timbro_origin en el archivo de configuración de Odoo.",
            ) from error
        self.origin = origin.rstrip("/")

    def find_invoice(self, invoice_reference: str) -> dict | None:
        invoices = self.invoices.list(invoice_reference=invoice_reference)["data"]
        if len(invoices) > 1:
            raise TimbroRefusal(
                "invoice_reference_response_invalid",
                "Timbro envió una búsqueda de factura que Odoo no reconoce",
                retryable=True,
                action="Inténtalo otra vez; si se repite, escríbenos.",
            )
        if invoices and invoices[0].get("invoiceReference") != invoice_reference:
            raise TimbroRefusal(
                "invoice_reference_response_invalid",
                "La factura recibida no corresponde a la referencia solicitada",
                action="Revísalo en Timbro antes de intentarlo otra vez.",
            )
        return invoices[0] if invoices else None

    # Stamp serves the routes below, but the contract the SDK is generated from does not.
    def numbering_readiness(self) -> dict:
        return self.request("GET", "/v1/fiscal-number-authorizations/readiness")

    def certificate_custody_readiness(self) -> dict:
        return self.request("GET", "/v1/certificate-custody/readiness")

    def register_webhook(self, url: str, idempotency_key: str) -> dict:
        # Stamp's registration takes only the URL and answers `signingSecret`, unlike the
        # Gateway body `webhook_endpoints.create` sends.
        return self.request("POST", "/v1/webhook-endpoints", body={"url": url}, idempotency_key=idempotency_key)
