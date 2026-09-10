# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import json
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

try:
    from .retry import is_retryable_http
except ImportError:  # direct import for the dependency-free transport tests
    from retry import is_retryable_http


@dataclass(frozen=True)
class TimbroResponse:
    status: int
    body: dict


class TimbroHttpError(RuntimeError):
    def __init__(self, code: str, message: str, *, status: int | None = None, retryable: bool = False, action: str):
        super().__init__(message)
        self.code = code
        self.status = status
        self.retryable = retryable
        self.action = action


class UrllibTransport:
    """Production HTTPS transport. Credentials never enter exception text."""

    def request(self, method: str, url: str, headers: dict[str, str], body: bytes | None) -> TimbroResponse:
        request = Request(url, data=body, headers=headers, method=method)
        try:
            with urlopen(request, timeout=30) as response:  # noqa: S310 - HTTPS is enforced by client
                raw = response.read()
                decoded = json.loads(raw.decode("utf-8")) if raw else {}
                return TimbroResponse(response.status, decoded)
        except HTTPError as exc:
            # Do not include the provider body: it can contain credentials or
            # personally identifying invoice data.
            raise TimbroHttpError(
                "http_error",
                f"Timbro returned HTTP {exc.code}",
                status=exc.code,
                retryable=is_retryable_http(exc.code),
                action="Inspect the Timbro operation diagnostics and retry if the error is transient.",
            ) from exc
        except (URLError, TimeoutError, OSError) as exc:
            raise TimbroHttpError(
                "transport_error",
                "Timbro could not be reached",
                retryable=True,
                action="Check the HTTPS origin and network policy; the outbox will retry.",
            ) from exc


class TimbroClient:
    """Small reviewed boundary around the source fiscal-operations API."""

    def __init__(self, origin: str, credential: str, transport=None):
        parsed = urlparse((origin or "").rstrip("/"))
        if parsed.scheme != "https" or not parsed.netloc:
            raise TimbroHttpError(
                "invalid_origin",
                "Timbro origin must be an HTTPS URL",
                retryable=False,
                action="Configure the exact HTTPS Timbro origin in Accounting settings.",
            )
        if not credential:
            raise TimbroHttpError(
                "credential_missing",
                "The Timbro source connection credential is not configured",
                retryable=False,
                action="Configure the sensitive credential through the deployment secret boundary.",
            )
        self.origin = origin.rstrip("/")
        self.credential = credential
        self.transport = transport or UrllibTransport()

    def _request(self, method: str, path: str, body: dict | None = None, extra_headers: dict[str, str] | None = None) -> dict:
        payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8") if body is not None else None
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.credential}",
        }
        headers.update(extra_headers or {})
        response = self.transport.request(method, f"{self.origin}{path}", headers, payload)
        if response.status < 200 or response.status >= 300:
            raise TimbroHttpError(
                "http_error",
                f"Timbro returned HTTP {response.status}",
                status=response.status,
                retryable=is_retryable_http(response.status),
                action="Inspect the provider diagnostics and retry if the error is transient.",
            )
        return response.body

    def issue(self, request: dict, idempotency_key: str) -> dict:
        return self._request(
            "POST", "/v1/fiscal-operations", request, {"Idempotency-Key": idempotency_key}
        )

    def get(self, operation_id: str) -> dict:
        return self._request("GET", f"/v1/fiscal-operations/{quote(operation_id, safe='')}")

    def find_by_source(self, source_record_id: str, revision: int) -> dict:
        return self._request(
            "GET",
            f"/v1/fiscal-operations/by-source/{quote(source_record_id, safe='')}/revisions/{revision}",
        )

    def artifact(self, operation_id: str, artifact_kind: str) -> dict:
        return self._request(
            "GET",
            f"/v1/fiscal-operations/{quote(operation_id, safe='')}/artifacts/{quote(artifact_kind, safe='')}",
        )
