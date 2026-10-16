# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

# `_lt` only marks text for extraction; `describe_error` translates it with `env._`.
# pylint: disable=prefer-env-translation

"""Odoo's connection to the Timbro API: the SDK bound to a company's credential, and its error vocabulary."""

from __future__ import annotations

import ast
import logging
import os
import re
import sys
import threading
from pathlib import Path

import httpx
from odoo.tools import config
from odoo.tools.translate import get_translated_module, get_translation
from timbro_invoices import (
    APIError,
    AuthenticationError,
    IntegrationCredential,
    PermissionDeniedError,
    RateLimitError,
    TimbroError,
    TimbroInvoices,
)

_logger = logging.getLogger(__name__)

_MANIFEST = ast.literal_eval((Path(__file__).parents[1] / "__manifest__.py").read_text())
VERSION = _MANIFEST["version"]
APPLICATION = f"odoo-timbro/{VERSION}"
# The SDK's own default origin, which Odoo signs in against when `timbro_base_url` is not set.
DEFAULT_API_ORIGIN = "https://api.timbro.do"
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


def api_origin() -> str:
    """The Timbro API origin Odoo calls and signs in against."""
    return base_url() or DEFAULT_API_ORIGIN


def credential_arguments(credential: str | IntegrationCredential) -> dict:
    """The SDK constructor argument for a company's credential: a pasted API key or the integration's own key."""
    if isinstance(credential, IntegrationCredential):
        return {"credential": credential}
    return {"api_key": credential}


def api_key_mode(api_key) -> str | None:
    """Return "test" or "live" for a complete API key, or None for anything else."""
    match = API_KEY_PATTERN.fullmatch(api_key) if isinstance(api_key, str) else None
    return match[1] if match else None


class Source(str):
    """English source text marked for translation, with the values its own placeholders take.

    Other add-ons mark their texts the same way in code that runs without Odoo, so a marked text is
    recognized by its `params` rather than by this class.
    """

    def __new__(cls, source: str, **params):
        text = super().__new__(cls, source)
        text.params = params
        return text


def _lt(source: str, **params) -> Source:
    return Source(source, **params)


def _is_source(value) -> bool:
    return isinstance(value, str) and hasattr(value, "params")


def render(template: str, params: dict) -> str:
    """The English text of a template; marked parameter values are expanded first."""
    if not params:
        return str(template)
    values = {
        key: (str(value) % value.params if value.params else str(value)) if _is_source(value) else value
        for key, value in params.items()
    }
    return str(template) % values


class TimbroRefusal(TimbroError):
    """A Timbro answer or connection state that Odoo refuses to act on.

    `message` and `action` are templates filled by `params`; `describe_error` translates them with the
    catalog of the add-on that raised the refusal, which is where the texts are extracted.
    """

    def __init__(self, code: str, message: str, *, action: str, retryable: bool = False, params: dict | None = None):
        self.params = params or {}
        super().__init__(render(message, self.params), code=code, retryable=retryable)
        self.template = message
        self.action = action
        self.module = get_translated_module(sys._getframe(1))

    def __str__(self) -> str:
        return self.message


def localized_text(env, module: str, template: str, params: dict) -> str:
    """Translate a template and its marked parameters with the catalog of `module`, then fill it in."""
    lang = env.lang or "en_US"
    values = {
        key: get_translation(module, lang, value, value.params) if _is_source(value) else value
        for key, value in params.items()
    }
    return get_translation(module, lang, template, values)


def recoverable(error: TimbroError) -> bool:
    """True when the same work may succeed later: Odoo retries it instead of blocking it."""
    return error.retryable or error.outcome_unknown


def describe_error(error: TimbroError, env) -> tuple[str, str]:
    """Return the message and next action for an SDK error, keyed by its code and class.

    The SDK's own text is English and goes only to the server log; see `error_text`.
    """
    if isinstance(error, TimbroRefusal):
        return (
            localized_text(env, error.module, error.template, error.params),
            localized_text(env, error.module, error.action, error.params),
        )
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
    integration = env.company._timbro_integration().credential_kind == "integration"
    if isinstance(error, AuthenticationError) and integration:
        return (
            env._("Timbro no longer accepts this integration"),
            env._("Connect again in Invoicing › Configuration › Settings."),
        )
    if isinstance(error, AuthenticationError):
        return (
            env._("Timbro does not recognize the API key"),
            env._("Paste a current API key in Invoicing › Configuration › Settings."),
        )
    if isinstance(error, PermissionDeniedError) and integration:
        return (
            env._("The integration does not have permission for this operation"),
            env._("Approve live mode for it in Timbro, under Settings › Connections."),
        )
    if isinstance(error, PermissionDeniedError):
        return (
            env._("The API key does not have permission for this operation"),
            env._(
                "Create an API key in Timbro with access to %(access)s and paste it in Settings.",
                access=env.company._timbro_key_access(),
            ),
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
    """The SDK on the shared connection pool, with a pasted API key or the integration's own key.

    `application` names the add-on that makes the calls, so Timbro can tell them apart.
    """

    def __init__(
        self,
        credential: str | IntegrationCredential,
        *,
        application: str | None = None,
        http_client: httpx.Client | None = None,
    ):
        options = {"base_url": base_url()} if base_url() else {}
        try:
            super().__init__(
                **credential_arguments(credential),
                http_client=http_client or shared_http_client(),
                application=application or APPLICATION,
                **options,
            )
        except ValueError as error:
            raise TimbroRefusal(
                "invalid_base_url",
                _lt("The Timbro API address must start with https://"),
                action=_lt("Fix timbro_base_url in the Odoo configuration file."),
            ) from error
