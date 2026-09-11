# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Durable, server-owned coordination of a POS check with Timbro Checkout."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError

from .checkout_mapping import (
    CheckoutMappingError,
    build_checkout_payment_request,
    canonical_sale_sha256,
    normalize_checkout_payment,
)

_logger = logging.getLogger(__name__)

ACTIVE_STATES = ("reserved", "creating", "collecting", "releasing", "reconciling")
# A failed coordination step is recoverable: the durable row may have been
# committed before a process or network failure. Reconcile it after restart
# instead of treating the local error as a remote terminal outcome.
TERMINAL_STATES = ("succeeded", "canceled", "expired", "declined", "blocked")
LEASE_MINUTES = 5


def _digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


class CheckoutAttempt(models.Model):
    _name = "pos_timbro.checkout_attempt"
    _description = "Intento POS de Timbro Checkout"
    _order = "id desc"
    _check_company_auto = True

    name = fields.Char(default=lambda self: f"Checkout {uuid.uuid4().hex[:12]}", readonly=True, copy=False, index=True)
    order_id = fields.Many2one(
        "pos.order", required=True, ondelete="restrict", index=True, copy=False,
        check_company=True,
    )
    company_id = fields.Many2one(related="order_id.company_id", store=True, index=True, readonly=True)
    config_id = fields.Many2one(related="order_id.config_id", store=True, index=True, readonly=True)
    environment = fields.Selection([("test", "Pruebas"), ("live", "Producción")], required=True, readonly=True, copy=False)
    state = fields.Selection([
        ("reserved", "Reservado"), ("creating", "Creando pago"), ("collecting", "Esperando pago"),
        ("reconciling", "Conciliando"), ("releasing", "Liberando autorización"),
        ("succeeded", "Pagado"), ("canceled", "Cancelado"), ("expired", "Expirado"),
        ("declined", "Rechazado"), ("failed", "Requiere acción"),
        ("blocked", "Bloqueado"),
    ], default="reserved", required=True, index=True, copy=False)
    payment_status = fields.Char(readonly=True, copy=False)
    payment_id = fields.Char(readonly=True, copy=False, index=True)
    checkout_url = fields.Char(readonly=True, copy=False)
    source_id = fields.Char(required=True, readonly=True, copy=False, index=True)
    source_version = fields.Char(required=True, readonly=True, copy=False)
    source_hash = fields.Char(required=True, readonly=True, copy=False, index=True)
    request_json = fields.Json(required=True, readonly=True, copy=False)
    sale_json = fields.Json(required=True, readonly=True, copy=False)
    payment_projection = fields.Json(readonly=True, copy=False)
    currency_id = fields.Many2one(related="order_id.currency_id", store=True, readonly=True)
    amount = fields.Monetary(currency_field="currency_id", readonly=True, copy=False)
    tip_amount = fields.Monetary(currency_field="currency_id", readonly=True, copy=False, default=0)
    idempotency_key = fields.Char(required=True, readonly=True, copy=False, index=True)
    cancel_idempotency_key = fields.Char(readonly=True, copy=False, index=True)
    lease_until = fields.Datetime(readonly=True, copy=False, index=True)
    retry_count = fields.Integer(default=0, readonly=True, copy=False)
    last_attempt_at = fields.Datetime(readonly=True, copy=False)
    last_error_code = fields.Char(readonly=True, copy=False)
    last_error_message = fields.Text(readonly=True, copy=False)
    action = fields.Text(readonly=True, copy=False)
    locked = fields.Boolean(default=True, readonly=True, copy=False, index=True)
    completed_at = fields.Datetime(readonly=True, copy=False)
    allocation_ids = fields.One2many("pos_timbro.checkout_allocation", "attempt_id", readonly=True)

    _payment_unique = models.Constraint(
        "unique(company_id, payment_id)", "A Checkout Payment can belong to only one company attempt.",
    )

    def _auto_init(self):
        result = super()._auto_init()
        self.env.cr.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS pos_timbro_checkout_attempt_active_order_unique
                 ON pos_timbro_checkout_attempt (order_id)
               WHERE state IN ('reserved', 'creating', 'collecting', 'reconciling', 'releasing')"""
        )
        return result

    @api.model
    def _safe_projection_fields(self):
        return ("attemptId", "state", "paymentStatus", "checkoutUrl", "source", "canCancel", "canRetry", "isLocked", "message", "action")

    def _safe_projection(self):
        self.ensure_one()
        return {
            "attemptId": self.id,
            "state": self.state,
            "paymentStatus": self.payment_status,
            "checkoutUrl": self.checkout_url,
            "source": {"id": self.source_id, "version": self.source_version},
            "canCancel": self.state in ACTIVE_STATES,
            "canRetry": self.state in ("failed", "declined", "expired", "canceled"),
            "isLocked": bool(self.locked),
            "message": self.last_error_message or self._state_message(),
            "action": self.action or self._state_action(),
        }

    def _state_message(self):
        return {
            "reserved": _("El cobro está reservado y listo para abrir Checkout."),
            "creating": _("Estamos creando el cobro seguro."),
            "collecting": _("El cliente debe completar el pago en Checkout."),
            "reconciling": _("Estamos confirmando el resultado del pago."),
            "releasing": _("La autorización se está liberando; la cuenta sigue bloqueada."),
            "succeeded": _("Pago confirmado; el pedido se está contabilizando."),
            "canceled": _("El intento fue cancelado y la cuenta puede iniciar un nuevo cobro."),
            "expired": _("El intento expiró; confirme el estado antes de iniciar otro cobro."),
            "declined": _("El pago fue rechazado; puede iniciar un nuevo intento."),
            "failed": _("El cobro requiere atención del operador."),
            "blocked": _("El intento pertenece a una instalación neutralizada y permanece bloqueado."),
        }.get(self.state, _("Estado de Checkout desconocido."))

    def _state_action(self):
        return {
            "reserved": _("Abra Checkout para continuar."),
            "collecting": _("Espere la confirmación o consulte el estado."),
            "releasing": _("Consulte el estado nuevamente antes de liberar la cuenta."),
            "failed": _("Revise el error y use Reintentar después de reconciliar el pago."),
        }.get(self.state, "")

    def _lock_row(self):
        self.ensure_one()
        self.env.cr.execute("SELECT id FROM pos_timbro_checkout_attempt WHERE id = %s FOR UPDATE", [self.id])
        self.invalidate_recordset()
        return self

    def _set_error(self, error, *, retryable=True):
        self.write({
            "state": "failed" if retryable else "declined",
            "locked": True,
            "retry_count": self.retry_count + 1,
            "last_attempt_at": fields.Datetime.now(),
            "last_error_code": getattr(error, "code", "checkout_error"),
            "last_error_message": str(error),
            "action": getattr(error, "action", _("Reconciliar el Payment en Checkout antes de continuar.")),
        })

    def _client(self):
        return self.config_id._checkout_client()

    @api.model
    def _create_for_order(self, order):
        order.ensure_one()
        order._timbro_checkout_lock_order()
        active = self.search([
            ("order_id", "=", order.id),
            "|", ("state", "in", ACTIVE_STATES), ("locked", "=", True),
        ], limit=1)
        if active:
            return active
        if order.state != "draft":
            raise UserError(_("Solo se puede reservar un pedido POS en borrador."))
        if order.payment_ids:
            raise UserError(_(
                "Esta cuenta ya tiene pagos de Odoo. Elimine esos pagos antes de reservarla para Checkout."
            ))
        config = order.config_id
        if not config.checkout_enabled:
            raise UserError(_("Checkout Timbro no está activado para esta configuración POS."))
        source_version = f"checkout-{uuid.uuid4().hex}"
        snapshot = order._timbro_checkout_snapshot(source_version)
        request = build_checkout_payment_request(
            snapshot,
            merchant_account_id=config.checkout_merchant_account_id,
            allow_splits=config.checkout_allow_splits,
            allow_tips=config.checkout_allow_tips,
        )
        source_hash = _digest({"source": snapshot["source"], "sale": request["sale"]})
        key = f"odoo-pos-checkout-{order.company_id.id}-{order.id}-{snapshot['source']['version']}-{source_hash[:16]}"
        return self.create({
            "order_id": order.id,
            "environment": config.checkout_environment,
            "source_id": snapshot["source"]["id"],
            "source_version": snapshot["source"]["version"],
            "source_hash": source_hash,
            "request_json": request,
            "sale_json": request["sale"],
            "amount": Decimal(request["sale"]["totals"]["total"]),
            "idempotency_key": key,
            "state": "reserved",
            "locked": True,
            "action": _("Abra Checkout para continuar."),
        })

    def _reconcile(self, payment=None):
        self.ensure_one()
        payment = payment or self._client().get_payment(self.payment_id)
        normalized = normalize_checkout_payment(
            payment,
            expected_source={"id": self.source_id, "version": self.source_version},
            expected_sale_sha256=canonical_sale_sha256(self.sale_json),
            expected_currency=self.currency_id.name,
            expected_amount_minor_units=int(
                (Decimal(str(self.amount)) * (Decimal(10) ** self.currency_id.decimal_places)).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            ),
        )
        values = {
            "payment_status": normalized["status"],
            "checkout_url": normalized.get("checkoutUrl"),
            "payment_projection": normalized,
            "last_attempt_at": fields.Datetime.now(),
            "tip_amount": Decimal(normalized["voluntaryTip"]["minorUnits"]) /
            (Decimal(10) ** self.currency_id.decimal_places),
        }
        if normalized["status"] in ("canceled", "expired"):
            values.update({"state": normalized["status"], "locked": False, "completed_at": fields.Datetime.now()})
            self.write(values)
            return normalized
        if normalized["status"] == "declined":
            # A definitive decline leaves no authorization to release. Allow
            # the operator to start a fresh attempt for the same draft check.
            values.update({"state": "declined", "locked": False, "completed_at": fields.Datetime.now()})
            self.write(values)
            return normalized
        if normalized["status"] == "succeeded":
            self.write({**values, "state": "reconciling", "locked": True})
            # Applying the buyer, tip, captured allocations, accounting and
            # invoice is one local transaction. A caught error must not leave a
            # partially paid POS order behind for the recovery worker.
            with self.env.cr.savepoint():
                self._apply_succeeded(normalized)
            self.write({"state": "succeeded", "locked": False, "completed_at": fields.Datetime.now(), "last_error_message": False, "action": False})
            return normalized
        self.write({**values, "state": "collecting", "locked": True})
        return normalized

    def _apply_succeeded(self, normalized):
        self.ensure_one()
        order = self.order_id
        order._timbro_checkout_apply_projection(self, normalized)

    def _find_existing_payment(self, client):
        """Recover a committed create after an Odoo/browser restart using the list cursor."""
        cursor = None
        reference = self.sale_json.get("reference")
        for _ in range(10):
            page = client.list_payments(cursor=cursor, sale_reference=reference, limit=50)
            for resource in page.get("data") or []:
                source = resource.get("source") or {}
                if source.get("id") == self.source_id and source.get("version") == self.source_version:
                    return resource
            next_cursor = page.get("nextCursor")
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return None

    def action_process(self):
        self.ensure_one()
        self._lock_row()
        if self.state in TERMINAL_STATES:
            return self._safe_projection()
        now = fields.Datetime.now()
        if self.lease_until and self.lease_until > now and self.last_attempt_at and self.last_attempt_at != now:
            return self._safe_projection()
        self.write({"lease_until": now + timedelta(minutes=LEASE_MINUTES), "last_attempt_at": now, "locked": True})
        try:
            if not self.payment_id:
                self.write({"state": "creating"})
                client = self._client()
                resource = self._find_existing_payment(client)
                resource = resource or client.create_payment(self.request_json, self.idempotency_key)
                payment_id = resource.get("id") if isinstance(resource, dict) else None
                if not payment_id:
                    raise ValidationError(_("Checkout no devolvió un identificador de Payment."))
                self.write({"payment_id": payment_id, "payment_status": resource.get("status"), "checkout_url": (resource.get("nextAction") or {}).get("url")})
            self.write({"state": "reconciling"})
            self._reconcile()
        except (CheckoutMappingError, Exception) as error:
            # Keep the durable row actionable. Do not expose remote response bodies or credentials.
            _logger.warning("Checkout attempt %s needs recovery: %s", self.id, getattr(error, "code", type(error).__name__))
            self._set_error(error, retryable=getattr(error, "retryable", True))
        finally:
            self.write({"lease_until": False})
        return self._safe_projection()

    def action_cancel(self):
        self.ensure_one()
        self._lock_row()
        if self.state in ("canceled", "expired"):
            return self._safe_projection()
        if self.state in ("succeeded", "declined", "failed") and not self.payment_id:
            self.write({"state": "canceled", "locked": False, "completed_at": fields.Datetime.now()})
            return self._safe_projection()
        if not self.payment_id:
            self.write({"state": "canceled", "locked": False, "completed_at": fields.Datetime.now()})
            return self._safe_projection()
        key = self.cancel_idempotency_key or f"{self.idempotency_key}-cancel"
        self.write({"state": "releasing", "locked": True, "cancel_idempotency_key": key})
        try:
            self._client().cancel_payment(self.payment_id, key)
            # POST is only a request. A fresh authenticated GET is the release proof.
            self._reconcile(self._client().get_payment(self.payment_id))
        except Exception as error:
            self._set_error(error, retryable=True)
        return self._safe_projection()

    @api.model
    def cron_recover(self, limit=50):
        attempts = self.sudo().search([
            ("state", "in", ("reserved", "creating", "collecting", "reconciling", "releasing", "failed")),
            "|", ("lease_until", "=", False), ("lease_until", "<", fields.Datetime.now()),
        ], limit=limit, order="last_attempt_at asc, id asc")
        for attempt in attempts:
            try:
                attempt.action_process()
            except Exception:
                _logger.exception("Unhandled Checkout recovery failure for attempt %s", attempt.id)
        return True


class CheckoutAllocation(models.Model):
    _name = "pos_timbro.checkout_allocation"
    _description = "Asignación capturada de Timbro Checkout"
    _order = "id"
    _check_company_auto = True

    attempt_id = fields.Many2one(
        "pos_timbro.checkout_attempt", required=True, ondelete="restrict", index=True,
        check_company=True,
    )
    order_id = fields.Many2one(related="attempt_id.order_id", store=True, index=True, readonly=True)
    company_id = fields.Many2one(related="attempt_id.company_id", store=True, index=True, readonly=True)
    allocation_id = fields.Char(required=True, readonly=True, copy=False, index=True)
    amount = fields.Monetary(currency_field="currency_id", required=True, readonly=True, copy=False)
    currency_id = fields.Many2one(related="attempt_id.currency_id", store=True, readonly=True)
    payment_method_summary = fields.Json(readonly=True, copy=False)
    pos_payment_id = fields.Many2one(
        "pos.payment", readonly=True, copy=False, ondelete="restrict", check_company=True,
    )

    _unique_allocation = models.Constraint(
        "unique(attempt_id, allocation_id)", "A captured Checkout allocation cannot be applied twice.",
    )
    _unique_payment = models.Constraint(
        "unique(pos_payment_id)", "An Odoo payment can belong to only one captured allocation.",
    )
