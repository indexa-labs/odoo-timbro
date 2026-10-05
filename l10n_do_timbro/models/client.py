# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from timbro_invoices import TimbroHttpError as InvoiceSdkHttpError
from timbro_invoices import TimbroInvoices

try:
    from .retry import is_retryable_http
except ImportError:  # direct import for the dependency-free transport tests
    from retry import is_retryable_http


MAX_HTTP_RESPONSE_BYTES = 10 * 1024 * 1024
MAX_ERROR_RESPONSE_BYTES = 1024 * 1024


@dataclass(frozen=True)
class TimbroResponse:
    status: int
    body: dict | bytes
    headers: dict[str, str] | None = None


@dataclass(frozen=True)
class TimbroInvoiceFile:
    invoice_id: str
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
    def __init__(
        self,
        code: str,
        message: str,
        *,
        status: int | None = None,
        path: str | None = None,
        request_id: str | None = None,
        problems: tuple[dict, ...] = (),
        retryable: bool = False,
        action: str,
    ):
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
            "La dirección del servicio de Timbro no es válida",
            retryable=False,
            action="Corrige l10n_do_timbro_origin en el archivo de configuración de Odoo.",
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
            "La dirección del servicio de Timbro debe empezar con https://",
            retryable=False,
            action="Corrige l10n_do_timbro_origin en el archivo de configuración de Odoo.",
        )
    return origin.rstrip("/")


class _RejectRedirects(HTTPRedirectHandler):
    """Never follow a redirect: it would forward the Authorization header to another host."""

    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


class UrllibTransport:
    """Production HTTPS transport. Credentials never enter exception text."""

    def __init__(self, opener=None):
        self.opener = opener or build_opener(_RejectRedirects())

    def request(self, method: str, url: str, headers: dict[str, str], body: bytes | None) -> TimbroResponse:
        request = Request(url, data=body, headers=headers, method=method)
        try:
            with self.opener.open(request, timeout=30) as response:
                raw = response.read(MAX_HTTP_RESPONSE_BYTES + 1)
                if len(raw) > MAX_HTTP_RESPONSE_BYTES:
                    raise TimbroHttpError(
                        "response_too_large",
                        "Timbro envió una respuesta demasiado grande",
                        retryable=False,
                        action="Revísalo en Timbro antes de intentarlo otra vez.",
                    )
                content_type = response.headers.get("Content-Type", "")
                decoded = json.loads(raw.decode("utf-8")) if raw and "json" in content_type else raw
                return TimbroResponse(response.status, decoded, dict(response.headers.items()))
        except HTTPError as exc:
            if 300 <= exc.code < 400:
                raise TimbroHttpError(
                    "redirect_rejected",
                    "Timbro respondió con una redirección, que Odoo no sigue",
                    status=exc.code,
                    retryable=False,
                    action="Revisa que l10n_do_timbro_origin apunte directamente al servicio de Timbro.",
                ) from exc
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
                "No pudimos comunicarnos con Timbro",
                retryable=True,
                action="Revisa la conexión a Internet de Odoo; lo intentaremos otra vez automáticamente.",
            ) from exc


class TimbroClient:
    """HTTPS boundary for issuing, retrieving, and sharing invoices."""

    def __init__(self, origin: str, credential: str, transport=None):
        self.origin = _validated_origin(origin, transport)
        self.credential = credential
        self.transport = transport or UrllibTransport()
        self.invoice_client = TimbroInvoices(
            credential,
            base_url=self.origin,
            transport=_InvoiceSdkTransport(transport) if transport is not None else None,
        )

    def _invoice_call(self, method, *args, **kwargs):
        try:
            return method(*args, **kwargs)
        except ValueError as error:
            # The SDK refuses a request that fails its schema before sending it;
            # resending the same payload can never succeed.
            path = getattr(error, "path", None)
            problems = (
                ({"path": str(path), "code": "invalid", "message": "no cumple el contrato de facturas de Timbro"},)
                if path
                else ()
            )
            raise TimbroHttpError(
                "invoice_request_invalid",
                "Timbro no aceptó los datos de la factura",
                path=str(path) if path else None,
                problems=problems,
                retryable=False,
                action="Corrige los datos de la factura en Odoo y vuelve a enviarla.",
            ) from error
        except InvoiceSdkHttpError as error:
            raise TimbroHttpError(
                error.code,
                "No pudimos completar la solicitud de factura en Timbro",
                status=error.status or None,
                request_id=error.request_id,
                path=error.path,
                problems=error.problems,
                retryable=error.retryable,
                action=(
                    "Inténtalo otra vez; si se repite, revisa la factura en Timbro."
                    if error.retryable
                    else "Corrige los datos indicados y vuelve a enviar la factura."
                ),
            ) from error

    def _request(
        self, method: str, path: str, body: dict | None = None, extra_headers: dict[str, str] | None = None
    ) -> dict:
        payload = (
            json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8") if body is not None else None
        )
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.credential}",
        }
        headers.update(extra_headers or {})
        response = self.transport.request(method, f"{self.origin}{path}", headers, payload)
        if response.status < 200 or response.status >= 300:
            raise _problem_error(response.body if isinstance(response.body, dict) else {}, response.status)
        if not isinstance(response.body, dict):
            raise TimbroHttpError(
                "invalid_json_response",
                "Timbro envió una respuesta que Odoo no reconoce",
                status=response.status,
                path=path,
                retryable=True,
                action="Inténtalo otra vez; si se repite, escríbenos.",
            )
        return response.body

    def create_invoice(self, request: dict) -> dict:
        return self._invoice_call(self.invoice_client.create_invoice, request)

    def preview_invoice(self, request: dict) -> dict:
        return self._invoice_call(self.invoice_client.preview_invoice, request)

    def retrieve_invoice(self, invoice_id: str) -> dict:
        return self._invoice_call(self.invoice_client.retrieve_invoice, invoice_id)

    def share_receipt(self, invoice_id: str) -> dict:
        return self._invoice_call(self.invoice_client.share_receipt, invoice_id)

    def find_invoice(self, invoice_reference: str) -> dict | None:
        page = self._invoice_call(self.invoice_client.list_invoices, invoice_reference=invoice_reference)
        invoices = page.get("data")
        if not isinstance(invoices, list) or len(invoices) > 1:
            raise TimbroHttpError(
                "invoice_reference_response_invalid",
                "Timbro envió una búsqueda de factura que Odoo no reconoce",
                retryable=True,
                action="Inténtalo otra vez; si se repite, escríbenos.",
            )
        if not invoices:
            return None
        invoice = invoices[0]
        if not isinstance(invoice, dict) or invoice.get("invoiceReference") != invoice_reference:
            raise TimbroHttpError(
                "invoice_reference_response_invalid",
                "La factura recibida no corresponde a la referencia solicitada",
                retryable=False,
                action="Revísalo en Timbro antes de intentarlo otra vez.",
            )
        return invoice

    def numbering_readiness(self) -> dict:
        return self._request("GET", "/v1/fiscal-number-authorizations/readiness")

    def certificate_custody_readiness(self) -> dict:
        return self._request("GET", "/v1/certificate-custody/readiness")

    def register_webhook(self, url: str, idempotency_key: str) -> dict:
        return self._request("POST", "/v1/webhook-endpoints", {"url": url}, {"Idempotency-Key": idempotency_key})

    def list_received_documents(
        self,
        *,
        cursor: str | None = None,
        limit: int = 20,
        state: str | None = None,
        response: str | None = None,
        recovery: str | None = None,
    ) -> dict:
        query = urlencode(
            {
                key: value
                for key, value in {
                    "cursor": cursor,
                    "limit": limit,
                    "state": state,
                    "response": response,
                    "recovery": recovery,
                }.items()
                if value is not None
            }
        )
        return self._request("GET", f"/v1/received-documents{'?' + query if query else ''}")

    def retrieve_received_document(self, received_document_id: str) -> dict:
        return self._request(
            "GET",
            f"/v1/received-documents/{quote(received_document_id, safe='')}",
        )

    def respond_to_received_document(
        self,
        received_document_id: str,
        decision: str,
        motive: str | None = None,
    ) -> dict:
        body = {"decision": decision}
        if motive is not None:
            body["motive"] = motive
        return self._request(
            "POST",
            f"/v1/received-documents/{quote(received_document_id, safe='')}/commercial-response",
            body,
        )

    def received_document_artifact(
        self,
        received_document_id: str,
    ) -> TimbroReceivedDocumentArtifact:
        path = f"/v1/received-documents/{quote(received_document_id, safe='')}/files/xml"
        response = self.transport.request(
            "GET",
            f"{self.origin}{path}",
            {
                "Accept": "application/xml",
                "Authorization": f"Bearer {self.credential}",
            },
            None,
        )
        if response.status < 200 or response.status >= 300:
            if isinstance(response.body, dict):
                raise _problem_error(response.body, response.status)
            raise TimbroHttpError(
                "received_document_http_error",
                f"Timbro respondió con el error HTTP {response.status}",
                status=response.status,
                path=path,
                retryable=is_retryable_http(response.status),
                action="Inténtalo otra vez.",
            )
        if not isinstance(response.body, bytes):
            raise TimbroHttpError(
                "received_document_not_binary",
                "Timbro envió el comprobante recibido en un formato inesperado",
                path=path,
                retryable=True,
                action="Inténtalo otra vez.",
            )
        headers = {key.lower(): value for key, value in (response.headers or {}).items()}
        media_type = headers.get("content-type", "").split(";", 1)[0].strip().lower()
        if media_type != "application/xml":
            raise TimbroHttpError(
                "received_document_media_type_invalid",
                "Timbro envió el comprobante recibido en un formato inesperado",
                path=path,
                retryable=True,
                action="Inténtalo otra vez.",
            )
        expected_digest = headers.get("timbro-artifact-sha256", "")
        if not expected_digest:
            raise TimbroHttpError(
                "received_document_integrity_missing",
                "Al comprobante recibido le falta su huella de integridad",
                path=path,
                retryable=True,
                action="Inténtalo otra vez.",
            )
        content = response.body
        if len(content) > 10 * 1024 * 1024:
            raise TimbroHttpError(
                "received_document_size_invalid",
                "El comprobante recibido pesa más de 10 MB",
                path=path,
                retryable=False,
                action="Revísalo en Timbro.",
            )
        digest = hashlib.sha256(content).hexdigest()
        if digest != expected_digest:
            raise TimbroHttpError(
                "received_document_integrity_mismatch",
                "El comprobante recibido no coincide con su huella de integridad",
                path=path,
                retryable=True,
                action="Inténtalo otra vez; si se repite, escríbenos.",
            )
        return TimbroReceivedDocumentArtifact(content, media_type, digest, len(content))

    def download_invoice_file(self, invoice_id: str, file_kind: str) -> TimbroInvoiceFile:
        if file_kind == "xml":
            artifact = self._invoice_call(self.invoice_client.download_xml, invoice_id)
        elif file_kind == "pdf":
            artifact = self._invoice_call(self.invoice_client.download_pdf, invoice_id)
        else:
            raise ValueError("file_kind must be xml or pdf")
        return TimbroInvoiceFile(
            artifact.invoice_id, artifact.content, artifact.media_type, artifact.sha256, len(artifact.content)
        )


class _InvoiceSdkTransport:
    """Adapts the existing Odoo transport injection for its isolated protocol tests."""

    def __init__(self, transport):
        self.transport = transport
        self.allow_http_for_tests = bool(getattr(transport, "allow_http_for_tests", False))

    def request(self, method, url, headers, body):
        response = self.transport.request(method, url, headers, body)
        content = response.body
        response_headers = response.headers or {}
        if isinstance(content, dict):
            content = json.dumps(content).encode("utf-8")
            response_headers = dict(response_headers)
            response_headers.setdefault(
                "Content-Type", "application/json" if response.status < 400 else "application/problem+json"
            )
        return response.status, content, response_headers


def _problem_error(problem: dict, status: int) -> TimbroHttpError:
    """Parse RFC 9457 without retaining the untrusted response body."""
    raw_problems = problem.get("problems") if isinstance(problem.get("problems"), list) else []
    problems = tuple(
        {key: str(item[key]) for key in ("path", "code", "message") if item.get(key)}
        for item in raw_problems
        if isinstance(item, dict)
    )
    first = problems[0] if problems else {}
    blockers = problem.get("issuanceBlockers") if isinstance(problem.get("issuanceBlockers"), list) else []
    blocker_codes = [str(item.get("code")) for item in blockers if isinstance(item, dict) and item.get("code")]
    details = first.get("message") or problem.get("title") or f"Timbro respondió con el error HTTP {status}"
    if blocker_codes:
        details = f"{details}; bloqueos: {', '.join(blocker_codes)}"
    return TimbroHttpError(
        str(problem.get("code") or problem.get("type") or "http_error"),
        details,
        status=status,
        path=first.get("path"),
        request_id=problem.get("requestId"),
        problems=problems,
        retryable=is_retryable_http(status),
        action="Corrige lo que indica Timbro e inténtalo otra vez.",
    )
