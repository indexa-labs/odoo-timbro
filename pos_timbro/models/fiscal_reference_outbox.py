# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Durable association of a canonical Timbro Invoice with its Checkout Payment."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from odoo import api, fields, models
from odoo.addons.l10n_do_timbro.models.retry import retry_delay
from odoo.exceptions import AccessError
from psycopg2 import IntegrityError
from timbro_payments import TimbroError

from .checkout_client import is_refused
from .fiscal_reference_contract import (
    FiscalReferenceContractError,
    build_invoice_association_request,
    canonical_sale_sha256,
    validate_invoice_association,
)

_logger = logging.getLogger(__name__)


class CheckoutFiscalReferenceOutbox(models.Model):
    _name = "pos_timbro.fiscal_reference_outbox"
    _description = "Bandeja de salida de asociaciones de facturas de Timbro Checkout"
    _order = "next_attempt_at, id"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", required=True, index=True, ondelete="cascade")
    config_id = fields.Many2one("pos.config", required=True, index=True, ondelete="restrict", check_company=True)
    move_id = fields.Many2one("account.move", index=True, ondelete="restrict", check_company=True)
    pos_order_id = fields.Many2one(
        "pos.order",
        string="POS order",
        index=True,
        ondelete="restrict",
        check_company=True,
    )
    attempt_id = fields.Many2one(
        "pos_timbro.checkout_attempt",
        required=True,
        index=True,
        ondelete="restrict",
        check_company=True,
    )
    payment_id = fields.Char(required=True, readonly=True, copy=False, index=True)
    source_id = fields.Char(required=True, readonly=True, copy=False, index=True)
    source_version = fields.Char(required=True, readonly=True, copy=False, index=True)
    sale_json = fields.Json(required=True, readonly=True, copy=False)
    sale_hash = fields.Char(required=True, readonly=True, copy=False, index=True)
    currency = fields.Char(required=True, readonly=True, copy=False, size=3)
    amount_minor_units = fields.Integer(required=True, readonly=True, copy=False)
    fiscal_document_revision = fields.Integer(readonly=True, copy=False)
    timbro_operation_id = fields.Char(required=True, readonly=True, copy=False, index=True)
    e_ncf = fields.Char(required=True, readonly=True, copy=False, index=True)
    accepted_at = fields.Char(required=True, readonly=True, copy=False)
    request_json = fields.Json(required=True, readonly=True, copy=False)
    idempotency_key = fields.Char(required=True, readonly=True, copy=False, index=True)
    state = fields.Selection(
        [
            ("pending", "Pendiente"),
            ("processing", "Procesando"),
            ("retry", "Reintentar"),
            ("succeeded", "Entregada"),
            ("blocked", "Requiere acción"),
        ],
        required=True,
        default="pending",
        readonly=True,
        index=True,
        copy=False,
    )
    attempt_count = fields.Integer(default=0, readonly=True, copy=False)
    next_attempt_at = fields.Datetime(default=fields.Datetime.now, readonly=True, index=True, copy=False)
    lease_until = fields.Datetime(readonly=True, copy=False)
    lease_token = fields.Char(readonly=True, copy=False)
    last_error_code = fields.Char(readonly=True, copy=False)
    last_error_message = fields.Text(readonly=True, copy=False)
    response_hash = fields.Char(readonly=True, copy=False)
    submitted_at = fields.Datetime(readonly=True, copy=False)
    completed_at = fields.Datetime(readonly=True, copy=False)

    _operation_unique = models.Constraint(
        "unique(company_id, timbro_operation_id)",
        "An accepted Timbro operation can be delivered to Checkout only once per company.",
    )
    _idempotency_unique = models.Constraint(
        "unique(idempotency_key)",
        "A Checkout fiscal-reference idempotency key can be used only once.",
    )
    _exactly_one_origin = models.Constraint(
        "CHECK ((move_id IS NOT NULL AND pos_order_id IS NULL) OR (move_id IS NULL AND pos_order_id IS NOT NULL))",
        "A fiscal reference must belong to one invoice or one POS order",
    )

    _identity_fields = frozenset(
        {
            "company_id",
            "config_id",
            "move_id",
            "pos_order_id",
            "attempt_id",
            "payment_id",
            "source_id",
            "source_version",
            "sale_json",
            "sale_hash",
            "currency",
            "amount_minor_units",
            "timbro_operation_id",
            "e_ncf",
            "accepted_at",
            "idempotency_key",
        }
    )

    @api.model
    def _queue_from_fiscal_projection(self, origin, projection, normalized):
        """Queue callback work after fiscal projection, without making HTTP calls."""
        if normalized.get("status") not in {"accepted", "accepted_with_findings"}:
            return self.browse()
        operation_id = projection.get("operation_id") or projection.get("id")
        fiscal_number = normalized.get("fiscal_number")
        accepted_at = projection.get("acceptedAt")
        if not operation_id or not fiscal_number or not accepted_at:
            return self.browse()

        orders = (origin.sudo() if origin._name == "pos.order" else origin.sudo().pos_order_ids).filtered(
            "checkout_attempt_id"
        )
        attempts = orders.mapped("checkout_attempt_id").filtered(
            lambda attempt: (
                attempt.payment_id
                and attempt.state == "succeeded"
                and attempt.source_id == origin.timbro_source_id
                and str(attempt.source_version) == str(origin.timbro_source_version)
            )
        )
        if len(attempts) != 1:
            return self.browse()
        attempt = attempts[0]
        currency = attempt.currency_id.name
        amount_minor_units = int(
            (Decimal(str(attempt.amount)) * (Decimal(10) ** attempt.currency_id.decimal_places)).quantize(
                Decimal("1"),
                rounding=ROUND_HALF_UP,
            )
        )
        request = build_invoice_association_request(operation_id)
        idempotency_key = f"odoo-pos-invoice-association-{origin.company_id.id}-{attempt.id}-{operation_id}"
        values = {
            "company_id": origin.company_id.id,
            "config_id": attempt.config_id.id,
            "move_id": origin.id if origin._name == "account.move" else False,
            "pos_order_id": origin.id if origin._name == "pos.order" else False,
            "attempt_id": attempt.id,
            "payment_id": attempt.payment_id,
            "source_id": attempt.source_id,
            "source_version": attempt.source_version,
            "sale_json": attempt.sale_json,
            "sale_hash": canonical_sale_sha256(attempt.sale_json),
            "currency": currency,
            "amount_minor_units": amount_minor_units,
            "timbro_operation_id": operation_id,
            "e_ncf": fiscal_number,
            "accepted_at": accepted_at,
            "request_json": request,
            "idempotency_key": idempotency_key,
        }
        Outbox = self.sudo().with_context(pos_timbro_internal_callback=True)
        existing = Outbox.search(
            [
                ("company_id", "=", origin.company_id.id),
                ("timbro_operation_id", "=", operation_id),
            ],
            limit=1,
        )
        if existing:
            existing._assert_same_identity(values)
            return existing
        try:
            with self.env.cr.savepoint():
                return Outbox.create(values)
        except IntegrityError:
            existing = Outbox.search(
                [
                    ("company_id", "=", origin.company_id.id),
                    ("timbro_operation_id", "=", operation_id),
                ],
                limit=1,
            )
            if existing:
                existing._assert_same_identity(values)
                return existing
            raise

    def _assert_same_identity(self, values):
        self.ensure_one()
        immutable = (
            "move_id",
            "pos_order_id",
            "attempt_id",
            "payment_id",
            "source_id",
            "source_version",
            "sale_hash",
            "currency",
            "amount_minor_units",
            "timbro_operation_id",
            "e_ncf",
            "accepted_at",
        )
        for field in immutable:
            actual = self[field]
            if self._fields[field].type == "many2one":
                actual = actual.id
            if actual != values[field]:
                raise FiscalReferenceContractError(
                    "checkout_invoice_association_identity_conflict",
                    "The accepted Invoice is already bound to different Checkout evidence.",
                )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su or not self.env.context.get("pos_timbro_internal_callback"):
            raise AccessError(self.env._("Checkout fiscal-reference rows are created only by fiscal coordination."))
        self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro", "pos_timbro")
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su or not self.env.context.get("pos_timbro_internal_callback"):
            raise AccessError(self.env._("Checkout fiscal-reference rows are immutable outside the delivery worker."))
        if self._identity_fields.intersection(vals):
            raise AccessError(self.env._("The accepted fiscal reference cannot be changed"))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_retained_reference(self):
        raise AccessError(self.env._("Checkout fiscal-reference rows cannot be deleted."))

    def _client(self):
        self.ensure_one()
        return self.config_id._checkout_client()

    def _invoice_source_client(self):
        self.ensure_one()
        return self.attempt_id.order_id.company_id._timbro_client()

    def _fenced_write(self, lease_token, values):
        values = {field: (None if value is False else value) for field, value in values.items()}
        self.env.cr.execute(
            f"UPDATE {self._table} SET {', '.join(f'{field} = %s' for field in values)} "
            "WHERE id = %s AND lease_token = %s AND state = 'processing'",
            (*values.values(), self.id, lease_token),
        )
        if self.env.cr.rowcount != 1:
            raise RuntimeError("The Checkout fiscal-reference outbox lease is no longer owned by this worker.")

    def _assert_lease(self, lease_token):
        self.env.cr.execute(
            f"SELECT id FROM {self._table} WHERE id = %s AND lease_token = %s AND state = 'processing' FOR UPDATE",
            (self.id, lease_token),
        )
        if not self.env.cr.fetchone():
            raise RuntimeError("The Checkout fiscal-reference outbox lease is no longer owned by this worker.")

    def _write_error(self, error, *, blocked=False, lease_token=None):
        values = {
            "state": "blocked" if blocked else "retry",
            "next_attempt_at": fields.Datetime.now() + retry_delay(self.attempt_count),
            "last_error_code": getattr(error, "code", "checkout_fiscal_reference_delivery_failed"),
            "last_error_message": str(error),
            "lease_until": False,
            "lease_token": False,
        }
        if lease_token:
            try:
                self._fenced_write(lease_token, values)
            except RuntimeError:
                return
        else:
            self.with_context(pos_timbro_internal_callback=True).write(values)

    def _process_claimed(self):
        self.ensure_one()
        lease_token = self.lease_token
        try:
            with self.env.cr.savepoint():
                try:
                    receipt = self._invoice_source_client().invoices.share_receipt(self.timbro_operation_id)
                    if not isinstance(receipt, dict) or receipt.get("invoiceId") != self.timbro_operation_id:
                        raise FiscalReferenceContractError(
                            "checkout_invoice_receipt_identity_conflict",
                            "Timbro returned a receipt for a different Invoice.",
                        )
                    with self._client() as client:
                        response = client.payments.attach_invoice(
                            self.payment_id,
                            {
                                "invoiceId": self.timbro_operation_id,
                                "receipt": {"id": receipt["id"], "accessToken": receipt["accessToken"]},
                            },
                        )
                    self._assert_lease(lease_token)
                    validate_invoice_association(
                        response,
                        payment_id=self.payment_id,
                        invoice_id=self.timbro_operation_id,
                        source_id=self.source_id,
                        source_version=self.source_version,
                        sale=self.sale_json,
                        currency=self.currency,
                        amount_minor_units=self.amount_minor_units,
                        decimal_places=self.attempt_id.currency_id.decimal_places,
                    )
                    response_hash = hashlib.sha256(
                        json.dumps(response, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
                    ).hexdigest()
                    self._fenced_write(
                        lease_token,
                        {
                            "state": "succeeded",
                            "response_hash": response_hash,
                            "submitted_at": fields.Datetime.now(),
                            "completed_at": fields.Datetime.now(),
                            "last_error_code": False,
                            "last_error_message": False,
                            "lease_until": False,
                            "lease_token": False,
                        },
                    )
                except TimbroError as error:
                    self._write_error(error, blocked=is_refused(error), lease_token=lease_token)
                except FiscalReferenceContractError as error:
                    self._write_error(error, blocked=not error.retryable, lease_token=lease_token)
                except RuntimeError:
                    raise
                except Exception:
                    _logger.exception("Unexpected Checkout fiscal-reference failure for row %s", self.id)
                    internal = FiscalReferenceContractError(
                        "checkout_fiscal_reference_worker_failure",
                        "Unexpected Checkout fiscal-reference delivery failure.",
                        retryable=True,
                        action="Inspect server logs and retry the callback row.",
                    )
                    self._write_error(internal, lease_token=lease_token)
        except RuntimeError:
            return

    @api.private
    @api.model
    def cron_drain(self, limit=20):
        """Claim and commit before each Checkout HTTP callback."""
        for _index in range(limit):
            now = fields.Datetime.now()
            token = str(uuid.uuid4())
            self.env.cr.execute(
                f"""UPDATE {self._table}
                       SET state = 'processing', attempt_count = attempt_count + 1,
                           lease_token = %s, lease_until = %s
                     WHERE id = (
                       SELECT id FROM {self._table}
                        WHERE ((state IN ('pending', 'retry') AND next_attempt_at <= %s)
                            OR (state = 'processing' AND lease_until IS NOT NULL AND lease_until <= %s))
                        ORDER BY next_attempt_at, id
                        FOR UPDATE SKIP LOCKED LIMIT 1
                     )
                   RETURNING id""",
                (token, now + timedelta(minutes=5), now, now),
            )
            claimed = self.env.cr.fetchone()
            if not claimed:
                break
            self.env["ir.cron"]._commit_progress()
            self.browse(claimed[0])._process_claimed()
            if not self.env["ir.cron"]._commit_progress(1):
                break
        return True


class TimbroFiscalOutboxCheckoutHook(models.Model):
    """Queue Checkout work as part of fiscal projection, never perform HTTP here."""

    _inherit = "l10n_do_timbro.outbox"

    def _apply_projection(self, projection):
        normalized = super()._apply_projection(projection)
        self.env["pos_timbro.fiscal_reference_outbox"].sudo()._queue_from_fiscal_projection(
            self._origin_record(),
            projection,
            normalized,
        )
        return normalized
