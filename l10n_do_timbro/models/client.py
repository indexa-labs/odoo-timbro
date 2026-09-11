# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import Request, urlopen

try:
    from .retry import is_retryable_http
except ImportError:  # direct import for the dependency-free transport tests
    from retry import is_retryable_http


TIMBRO_CONTRACT_VERSION = "2026-09-04"
MAX_HTTP_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_ERROR_RESPONSE_BYTES = 1024 * 1024


@dataclass(frozen=True)
class TimbroResponse:
    status: int
    body: dict | bytes
    headers: dict[str, str] | None = None


@dataclass(frozen=True)
class TimbroArtifact:
    artifact_id: str
    content: bytes
    media_type: str
    sha256: str
    byte_length: int


@dataclass(frozen=True)
class TimbroReceivedDocumentArtifact:
    content: bytes
    media_type: str
    sha256: str
    byte_length: int


class TimbroHttpError(RuntimeError):
    def __init__(self, code: str, message: str, *, status: int | None = None, path: str | None = None, request_id: str | None = None, problems: tuple[dict, ...] = (), retryable: bool = False, action: str):
        super().__init__(message)
        self.code = code
        self.status = status
        self.path = path
        self.request_id = request_id
        self.problems = problems
        self.retryable = retryable
        self.action = action


def _validated_origin(origin: str, transport=None) -> str:
    try:
        parsed = urlparse((origin or "").rstrip("/"))
        userinfo = parsed.username or parsed.password
    except ValueError as exc:
        raise TimbroHttpError(
            "invalid_origin",
            "Timbro origin is malformed",
            retryable=False,
            action="Configure the exact HTTPS Timbro origin.",
        ) from exc
    allow_http = bool(transport and getattr(transport, "allow_http_for_tests", False))
    if (
        parsed.scheme not in ({"https", "http"} if allow_http else {"https"})
        or not parsed.netloc
        or userinfo
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.fragment
    ):
        raise TimbroHttpError(
            "invalid_origin",
            "Timbro origin must be an HTTPS origin",
            retryable=False,
            action="Configure the exact HTTPS Timbro origin in Accounting settings.",
        )
    return origin.rstrip("/")


class UrllibTransport:
    """Production HTTPS transport. Credentials never enter exception text."""

    def request(self, method: str, url: str, headers: dict[str, str], body: bytes | None) -> TimbroResponse:
        request = Request(url, data=body, headers=headers, method=method)
        try:
            with urlopen(request, timeout=30) as response:  # noqa: S310 - HTTPS is enforced by client
                declared_length = response.headers.get("Content-Length")
                try:
                    declared_too_large = (
                        declared_length is not None
                        and int(declared_length) > MAX_HTTP_RESPONSE_BYTES
                    )
                except ValueError:
                    declared_too_large = False
                if declared_too_large:
                    raise TimbroHttpError(
                        "response_too_large",
                        "Timbro returned a response larger than the connector limit",
                        retryable=False,
                        action="Inspect the resource in Timbro before retrying",
                    )
                raw = response.read(MAX_HTTP_RESPONSE_BYTES + 1)
                if len(raw) > MAX_HTTP_RESPONSE_BYTES:
                    raise TimbroHttpError(
                        "response_too_large",
                        "Timbro returned a response larger than the connector limit",
                        retryable=False,
                        action="Inspect the resource in Timbro before retrying",
                    )
                content_type = response.headers.get("Content-Type", "")
                decoded = json.loads(raw.decode("utf-8")) if raw and "json" in content_type else raw
                return TimbroResponse(response.status, decoded, dict(response.headers.items()))
        except HTTPError as exc:
            # Do not include the provider body: it can contain credentials or
            # personally identifying invoice data.
            body = exc.read(MAX_ERROR_RESPONSE_BYTES + 1)
            problem = {}
            try:
                problem = json.loads(body.decode("utf-8")) if body else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                problem = {}
            raise _problem_error(problem, exc.code) from exc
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
        if not credential:
            raise TimbroHttpError(
                "credential_missing",
                "The Timbro source connection credential is not configured",
                retryable=False,
                action="Configure the sensitive credential through the deployment secret boundary.",
            )
        self.origin = _validated_origin(origin, transport)
        self.credential = credential
        self.transport = transport or UrllibTransport()

    def _request(self, method: str, path: str, body: dict | None = None, extra_headers: dict[str, str] | None = None) -> dict:
        payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8") if body is not None else None
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.credential}",
            "Timbro-Version": TIMBRO_CONTRACT_VERSION,
        }
        headers.update(extra_headers or {})
        response = self.transport.request(method, f"{self.origin}{path}", headers, payload)
        if response.status < 200 or response.status >= 300:
            raise _problem_error(response.body if isinstance(response.body, dict) else {}, response.status)
        if not isinstance(response.body, dict):
            raise TimbroHttpError(
                "invalid_json_response",
                "Timbro returned a successful response without a JSON resource",
                status=response.status,
                path=path,
                retryable=True,
                action="Retry the operation and inspect the Timbro service response if it persists.",
            )
        return response.body

    def issue(self, request: dict, idempotency_key: str) -> dict:
        # E44 and E46 carry their tagged, complete Fiscal intents through the
        # advanced admission operation. Common sales documents retain the
        # Source operation route and its smaller commercial vocabulary.
        path = "/v1/fiscal-intent-admissions" if "intent" in request else "/v1/fiscal-operations"
        return self._request(
            "POST", path, request, {"Idempotency-Key": idempotency_key}
        )

    def get(self, operation_id: str) -> dict:
        return self._request("GET", f"/v1/fiscal-operations/{quote(operation_id, safe='')}")

    def find_by_source(self, source_record_id: str, revision: int) -> dict:
        return self._request(
            "GET",
            f"/v1/fiscal-operations/by-source/{quote(source_record_id, safe='')}/revisions/{revision}",
        )

    def numbering_readiness(self) -> dict:
        return self._request("GET", "/v1/fiscal-number-authorizations/readiness")

    def certificate_custody_readiness(self) -> dict:
        return self._request("GET", "/v1/certificate-custody/readiness")

    def list_received_documents(
        self,
        *,
        cursor: str | None = None,
        limit: int = 20,
        state: str | None = None,
        response: str | None = None,
        recovery: str | None = None,
    ) -> dict:
        query = urlencode({
            key: value
            for key, value in {
                "cursor": cursor,
                "limit": limit,
                "state": state,
                "response": response,
                "recovery": recovery,
            }.items()
            if value is not None
        })
        return self._request("GET", f"/v1/received-documents{'?' + query if query else ''}")

    def get_received_document(self, fiscal_reception_id: str) -> dict:
        return self._request(
            "GET",
            f"/v1/received-documents/{quote(fiscal_reception_id, safe='')}",
        )

    def respond_to_received_document(
        self,
        fiscal_reception_id: str,
        decision: str,
        motive: str | None = None,
    ) -> dict:
        body = {"decision": decision}
        if motive is not None:
            body["motive"] = motive
        return self._request(
            "POST",
            f"/v1/received-documents/{quote(fiscal_reception_id, safe='')}/commercial-response",
            body,
        )

    def received_document_artifact(
        self,
        fiscal_reception_id: str,
    ) -> TimbroReceivedDocumentArtifact:
        path = f"/v1/received-documents/{quote(fiscal_reception_id, safe='')}/signed-document"
        response = self.transport.request(
            "GET",
            f"{self.origin}{path}",
            {
                "Accept": "application/xml",
                "Authorization": f"Bearer {self.credential}",
                "Timbro-Version": TIMBRO_CONTRACT_VERSION,
            },
            None,
        )
        if response.status < 200 or response.status >= 300:
            if isinstance(response.body, dict):
                raise _problem_error(response.body, response.status)
            raise TimbroHttpError(
                "received_document_http_error",
                f"Timbro returned HTTP {response.status}",
                status=response.status,
                path=path,
                retryable=is_retryable_http(response.status),
                action="Retry the received document download",
            )
        if not isinstance(response.body, bytes):
            raise TimbroHttpError(
                "received_document_not_binary",
                "Timbro returned a non-binary received document",
                path=path,
                retryable=True,
                action="Retry the received document download",
            )
        headers = {key.lower(): value for key, value in (response.headers or {}).items()}
        media_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type != "application/xml":
            raise TimbroHttpError(
                "received_document_media_type_invalid",
                "Timbro returned a received document with the wrong media type",
                path=path,
                retryable=True,
                action="Retry the received document download",
            )
        expected_digest = headers.get("timbro-artifact-sha256", "")
        expected_length = headers.get("content-length", "")
        if not expected_digest or not expected_length:
            raise TimbroHttpError(
                "received_document_integrity_missing",
                "The received document is missing its media type, digest, or byte length",
                path=path,
                retryable=True,
                action="Retry the received document download",
            )
        try:
            byte_length = int(expected_length)
        except (TypeError, ValueError) as exc:
            raise TimbroHttpError(
                "received_document_length_invalid",
                "The received document byte length is invalid",
                path=path,
                retryable=True,
                action="Retry the received document download",
            ) from exc
        content = response.body
        if len(content) > 10 * 1024 * 1024:
            raise TimbroHttpError(
                "received_document_size_invalid",
                "The received document exceeds the 10 MB import limit",
                path=path,
                retryable=False,
                action="Inspect the received document in Timbro",
            )
        digest = hashlib.sha256(content).hexdigest()
        if byte_length != len(content) or digest != expected_digest:
            raise TimbroHttpError(
                "received_document_integrity_mismatch",
                "The received document bytes do not match their integrity headers",
                path=path,
                retryable=True,
                action="Retry the received document download and inspect Timbro if it persists",
            )
        return TimbroReceivedDocumentArtifact(content, media_type, digest, byte_length)

    def artifact(self, operation_id: str, artifact_kind: str) -> TimbroArtifact:
        path = f"/v1/fiscal-operations/{quote(operation_id, safe='')}/artifacts/{quote(artifact_kind, safe='')}"
        response = self.transport.request(
            "GET", f"{self.origin}{path}",
            {
                "Accept": "application/pdf, application/xml, application/octet-stream",
                "Authorization": f"Bearer {self.credential}",
                "Timbro-Version": TIMBRO_CONTRACT_VERSION,
            },
            None,
        )
        if response.status < 200 or response.status >= 300:
            if isinstance(response.body, dict):
                raise _problem_error(response.body, response.status)
            raise TimbroHttpError(
                "artifact_http_error",
                f"Timbro returned HTTP {response.status}",
                status=response.status,
                path=path,
                retryable=is_retryable_http(response.status),
                action="Retry artifact retrieval after inspecting the operation.",
            )
        if not isinstance(response.body, bytes):
            raise TimbroHttpError(
                "artifact_not_binary",
                "Timbro returned a non-binary artifact body",
                path=path,
                retryable=True,
                action="Retry after the fiscal artifact is ready.",
            )
        content = response.body
        headers = {key.lower(): value for key, value in (response.headers or {}).items()}
        expected_length = headers.get("content-length")
        expected_digest = headers.get("timbro-artifact-sha256")
        artifact_id = headers.get("timbro-artifact-id")
        if not expected_length or not expected_digest or not artifact_id:
            raise TimbroHttpError(
                "artifact_integrity_missing",
                "The artifact response is missing required identity or integrity headers",
                path=path,
                retryable=True,
                action="Retry artifact retrieval and inspect the Timbro service response if it persists.",
            )
        try:
            length_matches = int(expected_length) == len(content)
        except (TypeError, ValueError) as exc:
            raise TimbroHttpError(
                "artifact_length_invalid",
                "The artifact length integrity header is invalid",
                path=path,
                retryable=True,
                action="Retry artifact retrieval.",
            ) from exc
        if not length_matches:
            raise TimbroHttpError(
                "artifact_length_mismatch",
                "The artifact length does not match its integrity header",
                path=path,
                retryable=True,
                action="Retry artifact retrieval.",
            )
        digest = hashlib.sha256(content).hexdigest()
        if expected_digest != digest:
            raise TimbroHttpError(
                "artifact_digest_mismatch",
                "The artifact digest does not match its integrity header",
                path=path,
                retryable=True,
                action="Retry artifact retrieval and investigate the Timbro service response.",
            )
        return TimbroArtifact(
            artifact_id,
            content,
            headers.get("content-type", "application/octet-stream"),
            digest,
            len(content),
        )


class TimbroDirectConnectionClient:
    """Unauthenticated, secret-bound device flow used by outbound-only Odoo installs."""

    def __init__(self, origin: str, transport=None):
        self.origin = _validated_origin(origin, transport)
        self.transport = transport or UrllibTransport()

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        headers: dict[str, str] | None = None,
        empty_ok: bool = False,
    ) -> dict | None:
        payload = (
            json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if body is not None
            else None
        )
        request_headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Timbro-Version": TIMBRO_CONTRACT_VERSION,
        }
        request_headers.update(headers or {})
        response = self.transport.request(
            method,
            f"{self.origin}{path}",
            request_headers,
            payload,
        )
        if response.status < 200 or response.status >= 300:
            raise _problem_error(
                response.body if isinstance(response.body, dict) else {},
                response.status,
            )
        if empty_ok and response.status == 204:
            return None
        if not isinstance(response.body, dict):
            raise TimbroHttpError(
                "invalid_json_response",
                "Timbro returned a successful response without a JSON resource",
                status=response.status,
                path=path,
                retryable=True,
                action="Retry the connection operation and inspect Timbro if it persists.",
            )
        return response.body

    def create(self, request: dict) -> dict:
        return self._request("POST", "/v1/direct-connection-requests", body=request)

    def poll(self, request_id: str, polling_secret: str) -> dict:
        path = f"/v1/direct-connection-requests/{quote(request_id, safe='')}/poll"
        return self._request(
            "GET",
            path,
            headers={"X-Timbro-Polling-Secret": polling_secret},
        )

    def exchange(self, request_id: str, polling_secret: str, code_verifier: str) -> dict:
        path = f"/v1/direct-connection-requests/{quote(request_id, safe='')}/exchange"
        return self._request(
            "POST",
            path,
            body={"code_verifier": code_verifier},
            headers={"X-Timbro-Polling-Secret": polling_secret},
        )

    def confirm(self, source_connection_id: str, credential: str) -> dict:
        path = f"/v1/source-connections/{quote(source_connection_id, safe='')}/confirm"
        return self._request(
            "POST",
            path,
            headers={"Authorization": f"Bearer {credential}"},
        )

    def cancel(self, request_id: str, polling_secret: str) -> None:
        path = f"/v1/direct-connection-requests/{quote(request_id, safe='')}/cancel"
        self._request(
            "POST",
            path,
            headers={"X-Timbro-Polling-Secret": polling_secret},
            empty_ok=True,
        )


def _problem_error(problem: dict, status: int) -> TimbroHttpError:
    """Parse RFC 9457 without retaining the untrusted response body."""
    raw_problems = problem.get("problems") if isinstance(problem.get("problems"), list) else []
    problems = tuple(
        {key: str(item[key]) for key in ("path", "code", "message") if item.get(key)}
        for item in raw_problems if isinstance(item, dict)
    )
    first = problems[0] if problems else {}
    blockers = problem.get("issuance_blockers") if isinstance(problem.get("issuance_blockers"), list) else []
    blocker_codes = [str(item.get("code")) for item in blockers if isinstance(item, dict) and item.get("code")]
    details = first.get("message") or problem.get("title") or f"Timbro returned HTTP {status}"
    if blocker_codes:
        details = f"{details}; blockers: {', '.join(blocker_codes)}"
    return TimbroHttpError(
        str(problem.get("code") or problem.get("type") or "http_error"), details,
        status=status, path=first.get("path"), request_id=problem.get("request_id"), problems=problems,
        retryable=is_retryable_http(status), action="Resolve the structured provider problem and retry if it is transient.",
    )
