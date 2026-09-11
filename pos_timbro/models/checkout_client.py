# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Server-only HTTP client for the Timbro merchant Payments API."""

from __future__ import annotations

import json
from urllib.parse import quote, urlencode

try:
    from odoo.addons.l10n_do_timbro.models.client import (
        TimbroHttpError,
        UrllibTransport,
        _problem_error,
        _validated_origin,
    )
except ImportError:  # dependency-free transport tests
    from client import (  # type: ignore[no-redef]
        TimbroHttpError,
        UrllibTransport,
        _problem_error,
        _validated_origin,
    )


# The Payments and fiscal services are independently versioned public APIs.
# Never reuse the fiscal Source version here: a connector can upgrade either
# contract without silently changing the other wire surface.
TIMBRO_PAYMENTS_CONTRACT_VERSION = "2026-09-07"


class TimbroPaymentsClient:
    """A narrow merchant client; payer and provider secrets never cross this boundary."""

    def __init__(self, origin: str, secret_key: str, transport=None):
        if not secret_key:
            raise TimbroHttpError(
                "payment_credential_missing",
                "The Timbro Payments merchant credential is not configured",
                retryable=False,
                action="Configure the credential through the Odoo deployment secret boundary.",
            )
        self.origin = _validated_origin(origin, transport)
        self.secret_key = secret_key
        self.transport = transport or UrllibTransport()

    def _request(
        self,
        method: str,
        path: str,
        *,
        body: dict | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        payload = (
            json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            if body is not None
            else None
        )
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.secret_key}",
            "Timbro-Version": TIMBRO_PAYMENTS_CONTRACT_VERSION,
        }
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        response = self.transport.request(method, f"{self.origin}{path}", headers, payload)
        if response.status < 200 or response.status >= 300:
            raise _problem_error(
                response.body if isinstance(response.body, dict) else {}, response.status
            )
        if not isinstance(response.body, dict):
            raise TimbroHttpError(
                "invalid_payment_response",
                "Timbro returned a successful response without a Payment resource",
                status=response.status,
                path=path,
                retryable=True,
                action="Retrieve the authoritative Payment again.",
            )
        return response.body

    def create_payment(self, request: dict, idempotency_key: str) -> dict:
        return self._request(
            "POST", "/v1/payments", body=request, idempotency_key=idempotency_key
        )

    def get_payment(self, payment_id: str) -> dict:
        return self._request("GET", f"/v1/payments/{quote(payment_id, safe='')}")

    def create_refund(self, request: dict, idempotency_key: str) -> dict:
        """Create a durable full or partial refund request for a captured Payment."""
        return self._request(
            "POST", "/v1/refunds", body=request, idempotency_key=idempotency_key
        )

    def get_refund(self, refund_id: str) -> dict:
        """Read the authoritative refund projection after an uncertain request."""
        return self._request("GET", f"/v1/refunds/{quote(refund_id, safe='')}")

    def attach_refund_fiscal_coordination(
        self,
        refund_id: str,
        request: dict,
        idempotency_key: str,
    ) -> dict:
        """Record an externally accepted fiscal note without asserting payment success."""
        return self._request(
            "POST",
            f"/v1/refunds/{quote(refund_id, safe='')}/fiscal-coordination",
            body=request,
            idempotency_key=idempotency_key,
        )

    def list_refunds(
        self,
        *,
        payment_id: str | None = None,
        cursor: str | None = None,
        limit: int = 20,
    ) -> dict:
        query = urlencode(
            [
                (key, value)
                for key, value in (
                    ("paymentId", payment_id),
                    ("cursor", cursor),
                    ("limit", str(limit)),
                )
                if value is not None
            ]
        )
        return self._request("GET", f"/v1/refunds?{query}")

    def cancel_payment(self, payment_id: str, idempotency_key: str) -> dict:
        """Request cancellation; callers must GET before treating release as confirmed."""
        return self._request(
            "POST",
            f"/v1/payments/{quote(payment_id, safe='')}/cancel",
            idempotency_key=idempotency_key,
        )

    def attach_fiscal_document(
        self,
        payment_id: str,
        request: dict,
        idempotency_key: str,
    ) -> dict:
        return self._request(
            "POST",
            f"/v1/payments/{quote(payment_id, safe='')}/fiscal-document-reference",
            body=request,
            idempotency_key=idempotency_key,
        )

    def list_payments(
        self,
        *,
        cursor: str | None = None,
        limit: int = 20,
        sale_reference: str | None = None,
        status: str | None = None,
        created_after: str | None = None,
    ) -> dict:
        query = urlencode(
            [
                (key, value)
                for key, value in (
                    ("cursor", cursor),
                    ("limit", str(limit)),
                    ("saleReference", sale_reference),
                    ("status", status),
                    ("createdAfter", created_after),
                )
                if value is not None
            ]
        )
        return self._request("GET", f"/v1/payments?{query}")
