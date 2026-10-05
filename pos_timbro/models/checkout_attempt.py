# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Durable, server-owned coordination of a POS check with Timbro Checkout."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError
from timbro_payments import TimbroError

from .checkout_client import describe_error, is_refused
from .checkout_mapping import (
    DOCUMENT_TYPES,
    PAYMENT_STATUSES,
    CheckoutMappingError,
    build_checkout_payment_request,
    canonical_sale_sha256,
    normalize_checkout_payment,
)

_logger = logging.getLogger(__name__)

ACTIVE_STATES = ("reserved", "creating", "collecting", "releasing", "reconciling")
# A failed coordination step is recoverable: the durable row may have been
# committed before a process or network failure. Reconcile it after restart
# instead of treating the local error as a remote terminal outcome. A refused
# create never took effect, so it is terminal and distinct from a decline.
TERMINAL_STATES = ("succeeded", "canceled", "expired", "declined", "refused", "blocked")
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
        "pos.order",
        required=True,
        ondelete="restrict",
        index=True,
        copy=False,
        check_company=True,
    )
    company_id = fields.Many2one(related="order_id.company_id", store=True, index=True, readonly=True)
    config_id = fields.Many2one(related="order_id.config_id", store=True, index=True, readonly=True)
    environment = fields.Selection(
        [("test", "Pruebas"), ("live", "Producción")],
        required=True,
        readonly=True,
        copy=False,
    )
    state = fields.Selection(
        [
            ("reserved", "Reservado"),
            ("creating", "Creando pago"),
            ("collecting", "Esperando pago"),
            ("reconciling", "Conciliando"),
            ("releasing", "Liberando autorización"),
            ("succeeded", "Pagado"),
            ("canceled", "Cancelado"),
            ("expired", "Expirado"),
            ("declined", "Rechazado"),
            ("refused", "Solicitud no aceptada"),
            ("failed", "Requiere acción"),
            ("blocked", "Bloqueado"),
        ],
        default="reserved",
        required=True,
        index=True,
        copy=False,
    )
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
        "unique(company_id, payment_id)",
        "A Checkout Payment can belong to only one company attempt.",
    )

    _active_order_unique = models.UniqueIndex(
        "(order_id) WHERE state IN ('reserved', 'creating', 'collecting', 'reconciling', 'releasing')",
        "This order already has an active Checkout attempt",
    )

    @api.model_create_multi
    def create(self, vals_list):
        self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro", "pos_timbro")
        return super().create(vals_list)

    @api.model
    def _safe_projection_fields(self):
        return (
            "attemptId",
            "state",
            "paymentStatus",
            "checkoutUrl",
            "source",
            "canCancel",
            "canRetry",
            "isLocked",
            "message",
            "action",
        )

    def _safe_projection(self):
        self.ensure_one()
        return {
            "attemptId": self.id,
            "state": self.state,
            "paymentStatus": self.payment_status,
            "checkoutUrl": self.checkout_url,
            "source": {"id": self.source_id, "version": self.source_version},
            "canCancel": self.state in ACTIVE_STATES,
            "canRetry": self.state in ("failed", "declined", "refused", "expired", "canceled"),
            "isLocked": bool(self.locked),
            "message": self.last_error_message or self._state_message(),
            "action": self.action or False,
        }

    def _state_message(self):
        waiting = self.env._("Esperando el pago")
        unknown = self.env._("No sabemos si el pago se completó. No cobres otra vez. Presiona «Revisar ahora».")
        return {
            "reserved": waiting,
            "creating": waiting,
            "collecting": waiting,
            "reconciling": unknown,
            "releasing": unknown,
            "failed": unknown,
            "succeeded": self.env._("Pago aprobado. La factura se emite aparte."),
            "declined": self.env._("El pago fue rechazado. Pide otra forma de pago."),
            "refused": self.env._("Timbro no aceptó este cobro. Corrige la cuenta y cobra otra vez."),
            "canceled": self.env._("Cobro cancelado. Puedes cobrar otra vez."),
            "expired": self.env._("El enlace de pago venció. Puedes cobrar otra vez."),
            "blocked": self.env._("Este cobro quedó bloqueado. Avisa a quien administra Odoo."),
        }[self.state]

    def _lock_row(self):
        self.ensure_one()
        self.env.cr.execute("SELECT id FROM pos_timbro_checkout_attempt WHERE id = %s FOR UPDATE", [self.id])
        self.invalidate_recordset()
        return self

    def _set_error(self, error):
        if isinstance(error, TimbroError):
            message, action = describe_error(error, self.env)
        else:
            message = str(error)
            action = getattr(error, "action", self.env._("Reconciliar el Payment en Checkout antes de continuar."))
        refused = is_refused(error) and not self.payment_id
        self.write(
            {
                "state": "refused" if refused else "failed",
                "locked": not refused,
                "completed_at": fields.Datetime.now() if refused else False,
                "retry_count": self.retry_count + 1,
                "last_attempt_at": fields.Datetime.now(),
                "last_error_code": getattr(error, "code", "checkout_error"),
                "last_error_message": message,
                "action": action,
            }
        )

    def _client(self):
        return self.config_id._checkout_client()

    @api.model
    def _create_for_order(self, order):
        order.ensure_one()
        if order.l10n_do_pos_fiscal_family != "e":
            raise UserError(self.env._("Checkout fiscal capture is available only for E-series POS sales."))
        order._timbro_checkout_lock_order()
        active = self.search(
            [
                ("order_id", "=", order.id),
                "|",
                ("state", "in", ACTIVE_STATES),
                ("locked", "=", True),
            ],
            limit=1,
        )
        if active:
            return active
        if order.state != "draft":
            raise UserError(self.env._("Solo se puede reservar un pedido POS en borrador."))
        if order.payment_ids:
            raise UserError(
                self.env._("Esta cuenta ya tiene pagos de Odoo. Elimine esos pagos antes de reservarla para Checkout.")
            )
        config = order.config_id
        if not config.checkout_enabled:
            raise UserError(self.env._("Checkout Timbro no está activado para esta configuración POS."))
        environment = config.company_id._timbro_payments_environment()
        if not environment:
            raise UserError(self.env._("Un administrador debe pegar la clave de pagos de Timbro en Ajustes."))
        source_version = f"checkout-{uuid.uuid4().hex}"
        snapshot = order._timbro_checkout_snapshot(source_version)
        request = build_checkout_payment_request(
            snapshot,
            merchant_account_id=config.checkout_merchant_account_id,
            allow_splits=config.checkout_allow_splits,
            allow_tips=config.checkout_allow_tips,
        )
        config.check_timbro_sale_readiness(
            snapshot["document_type"],
            session_id=order.session_id.id,
        )
        if order.l10n_do_pos_fiscal_family == "e":
            company = config.company_id.sudo()
            request["invoicing"]["allowedTypes"] = sorted(
                f"E{code}" for code in DOCUMENT_TYPES if company._timbro_can_issue(code)
            )
        sale = {
            "kind": "itemized",
            "reference": request["saleReference"],
            "currency": request["currency"],
            "items": request["items"],
            "totals": request["expectedTotals"],
        }
        source_hash = _digest({"source": snapshot["source"], "sale": sale})
        return self.create(
            {
                "order_id": order.id,
                "environment": environment,
                "source_id": snapshot["source"]["id"],
                "source_version": snapshot["source"]["version"],
                "source_hash": source_hash,
                "request_json": request,
                "sale_json": sale,
                "amount": Decimal(request["expectedTotals"]["total"]),
                "state": "reserved",
                "locked": True,
                "action": self.env._("Abra Checkout para continuar."),
            }
        )

    def _reconcile(self, payment):
        self.ensure_one()
        if payment.get("isLiveMode") is not (self.environment == "live"):
            raise CheckoutMappingError(
                "checkout_payment_mode_conflict",
                self.env._("El pago no corresponde al modo de la clave de pagos de este cobro."),
                self.env._("Pide a quien administra Odoo que revise la clave de pagos de Timbro en Ajustes."),
            )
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
            expected_decimal_places=self.currency_id.decimal_places,
        )
        values = {
            "payment_status": normalized["status"],
            "checkout_url": normalized.get("checkoutUrl"),
            "payment_projection": normalized,
            "last_attempt_at": fields.Datetime.now(),
            "last_error_code": False,
            "last_error_message": False,
            "action": False,
            "tip_amount": Decimal(normalized["voluntaryTip"]["minorUnits"])
            / (Decimal(10) ** self.currency_id.decimal_places),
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
            self.write(
                {
                    "state": "succeeded",
                    "locked": False,
                    "completed_at": fields.Datetime.now(),
                    "last_error_message": False,
                    "action": False,
                }
            )
            return normalized
        if normalized["status"] not in PAYMENT_STATUSES:
            _logger.warning("Checkout attempt %s has an unrecognized Payment status; reconciling again", self.id)
            self.write({**values, "state": "reconciling", "locked": True})
            return normalized
        self.write({**values, "state": "collecting", "locked": True})
        return normalized

    def _apply_succeeded(self, normalized):
        self.ensure_one()
        order = self.order_id
        order._timbro_checkout_apply_projection(self, normalized)

    def _find_existing_payment(self, client):
        """Find a create that reached Timbro before Odoo recorded its answer."""
        page = client.payments.list(payment_reference=self.request_json["paymentReference"], limit=1)
        return next(iter(page["data"]), None)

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
            with self._client() as client:
                self._process(client)
        except (TimbroError, CheckoutMappingError, UserError) as error:
            # Keep the durable row actionable. Do not expose remote response bodies or credentials.
            _logger.warning(
                "Checkout attempt %s needs recovery: %s",
                self.id,
                getattr(error, "code", type(error).__name__),
            )
            self._set_error(error)
        finally:
            self.write({"lease_until": False})
        return self._safe_projection()

    def _process(self, client):
        if not self.payment_id:
            self.write({"state": "creating"})
            resource = self._find_existing_payment(client)
            if not resource:
                document_type = self.request_json["invoicing"]["type"]
                document_code = next(
                    (code for code in DOCUMENT_TYPES if f"E{code}" == document_type),
                    None,
                )
                if not document_code:
                    raise CheckoutMappingError(
                        "checkout_document_type_invalid",
                        "Checkout no conservó un tipo de factura E-series válido",
                        "Reserva la cuenta otra vez antes de intentar el cobro.",
                    )
                self.order_id.config_id.check_timbro_sale_readiness(
                    document_code,
                    session_id=self.order_id.session_id.id,
                )
                resource = client.payments.create(self.request_json)
            payment_id = resource.get("id") if isinstance(resource, dict) else None
            if not payment_id:
                raise ValidationError(self.env._("Checkout no devolvió un identificador de Payment."))
            self.write({"payment_id": payment_id})
        self.write({"state": "reconciling"})
        self._reconcile(client.payments.retrieve(self.payment_id))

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
        self.write({"state": "releasing", "locked": True})
        try:
            with self._client() as client:
                client.payments.cancel(self.payment_id)
                # POST is only a request. A fresh authenticated GET is the release proof.
                self._reconcile(client.payments.retrieve(self.payment_id))
        except (TimbroError, CheckoutMappingError, UserError) as error:
            self._set_error(error)
        return self._safe_projection()

    @api.private
    @api.model
    def cron_recover(self, limit=50):
        attempts = self.sudo().search(
            [
                ("state", "in", ("reserved", "creating", "collecting", "reconciling", "releasing", "failed")),
                "|",
                ("lease_until", "=", False),
                ("lease_until", "<", fields.Datetime.now()),
            ],
            limit=limit,
            order="last_attempt_at asc, id asc",
        )
        for attempt in attempts:
            try:
                # A framework error must roll back this attempt before the batch continues.
                with self.env.cr.savepoint():
                    attempt.action_process()
            except Exception:
                _logger.exception("Unhandled Checkout recovery failure for attempt %s", attempt.id)
        return True
