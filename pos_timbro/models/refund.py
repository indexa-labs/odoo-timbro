# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Durable POS refund coordination for the server-owned Checkout boundary."""

from __future__ import annotations

import hashlib
import json
import logging
import uuid
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError


_logger = logging.getLogger(__name__)
REFUND_LEASE_MINUTES = 5
REFUND_TERMINAL_STATES = ("completed", "payment_declined")


def _digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def _minor_units(amount, currency):
    quantum = Decimal("1")
    value = (Decimal(str(amount)) * (Decimal(10) ** currency.decimal_places)).quantize(
        quantum, rounding=ROUND_HALF_UP,
    )
    return int(value)


class CheckoutRefund(models.Model):
    _name = "pos_timbro.checkout_refund"
    _description = "Timbro Checkout POS Refund"
    _order = "id desc"

    name = fields.Char(
        default=lambda self: f"Refund {uuid.uuid4().hex[:12]}",
        readonly=True,
        copy=False,
        index=True,
    )
    order_id = fields.Many2one("pos.order", required=True, ondelete="restrict", index=True, copy=False)
    company_id = fields.Many2one(related="order_id.company_id", store=True, readonly=True, index=True)
    original_move_id = fields.Many2one(
        "account.move", related="order_id.account_move", store=True, readonly=True, index=True,
    )
    attempt_id = fields.Many2one(
        "pos_timbro.checkout_attempt", required=True, ondelete="restrict", index=True, copy=False,
    )
    payment_id = fields.Char(string="Checkout Payment", required=True, readonly=True, copy=False, index=True)
    allocation_ids = fields.Many2many(
        "pos_timbro.checkout_allocation",
        "pos_timbro_refund_allocation_rel",
        "refund_id",
        "allocation_id",
        string="Checkout allocations",
        readonly=True,
        copy=False,
    )
    allocation_id = fields.Many2one(
        "pos_timbro.checkout_allocation",
        string="Primary Checkout allocation",
        readonly=True,
        copy=False,
        index=True,
    )
    refund_move_id = fields.Many2one(
        "account.move", string="Odoo refund move", readonly=True, copy=False, index=True,
        ondelete="restrict", check_company=True,
    )
    currency_id = fields.Many2one(related="attempt_id.currency_id", store=True, readonly=True)
    amount = fields.Monetary(currency_field="currency_id", required=True, readonly=True, copy=False)
    kind = fields.Selection(
        [("partial", "Parcial"), ("full", "Total")], required=True, readonly=True, copy=False,
    )
    reference = fields.Char(required=True, readonly=True, copy=False)
    source_id = fields.Char(required=True, readonly=True, copy=False, index=True)
    source_version = fields.Char(required=True, readonly=True, copy=False)
    idempotency_key = fields.Char(required=True, readonly=True, copy=False, index=True)
    request_json = fields.Json(required=True, readonly=True, copy=False)
    refund_id = fields.Char(string="Gateway refund", readonly=True, copy=False, index=True)
    refund_projection = fields.Json(readonly=True, copy=False)
    payment_refund_status = fields.Selection(
        [
            ("not_attempted", "No solicitado"),
            ("pending", "Pendiente"),
            ("processing", "Procesando"),
            ("succeeded", "Dinero devuelto"),
            ("declined", "Rechazado"),
            ("unknown", "Resultado desconocido"),
            ("operator_required", "Requiere operador"),
        ], default="not_attempted", required=True, readonly=True, copy=False, index=True,
    )
    provider_status = fields.Selection(
        [
            ("not_attempted", "No solicitado"),
            ("pending", "Pendiente"),
            ("succeeded", "Dinero devuelto"),
            ("declined", "Rechazado"),
            ("unknown", "Resultado desconocido"),
            ("operator_required", "Requiere operador"),
        ], readonly=True, copy=False,
    )
    provider_reference = fields.Char(readonly=True, copy=False)
    provider_message = fields.Text(readonly=True, copy=False)
    fiscal_status = fields.Selection(
        [
            ("not_requested", "No solicitado"),
            ("pending", "Pendiente"),
            ("accepted", "Nota aceptada"),
            ("rejected", "Nota rechazada"),
            ("operator_required", "Requiere operador"),
        ], default="not_requested", required=True, readonly=True, copy=False, index=True,
    )
    fiscal_document_id = fields.Char(readonly=True, copy=False, index=True)
    fiscal_reference = fields.Char(readonly=True, copy=False)
    state = fields.Selection(
        [
            ("draft", "Reservado"),
            ("requesting", "Solicitando devolución"),
            ("payment_pending", "Devolución pendiente"),
            ("payment_succeeded", "Dinero devuelto"),
            ("payment_declined", "Devolución rechazada"),
            ("payment_unknown", "Resultado de dinero desconocido"),
            ("operator_required", "Requiere acción"),
            ("fiscal_pending", "Nota fiscal pendiente"),
            ("completed", "Devolución y nota conciliadas"),
            ("failed", "Requiere recuperación"),
        ], default="draft", required=True, readonly=True, copy=False, index=True,
    )
    retry_count = fields.Integer(default=0, readonly=True, copy=False)
    lease_until = fields.Datetime(readonly=True, copy=False, index=True)
    last_attempt_at = fields.Datetime(readonly=True, copy=False)
    last_error_code = fields.Char(readonly=True, copy=False)
    last_error_message = fields.Text(readonly=True, copy=False)
    action = fields.Text(readonly=True, copy=False)
    completed_at = fields.Datetime(readonly=True, copy=False)

    _source_unique = models.Constraint(
        "unique(company_id, source_id, source_version)",
        "Una coordenada de devolución Checkout solo puede reservarse una vez.",
    )
    _idempotency_unique = models.Constraint(
        "unique(company_id, idempotency_key)",
        "Una clave de idempotencia Checkout solo puede usarse una vez.",
    )
    _refund_unique = models.Constraint(
        "unique(company_id, refund_id)",
        "Un recurso Refund solo puede pertenecer a una coordinación Odoo.",
    )

    def _lock_row(self):
        self.ensure_one()
        self.env.cr.execute(
            "SELECT id FROM pos_timbro_checkout_refund WHERE id = %s FOR UPDATE", [self.id]
        )
        self.invalidate_recordset()
        return self

    def _state_message(self):
        return {
            "draft": _("La devolución está reservada y lista para solicitarse."),
            "requesting": _("Estamos solicitando la devolución al Gateway."),
            "payment_pending": _("El resultado del dinero devuelto aún no es final."),
            "payment_succeeded": _("El dinero fue devuelto; la nota fiscal sigue pendiente."),
            "payment_declined": _("El proveedor rechazó la devolución; puede revisar y corregirla."),
            "payment_unknown": _("No se puede confirmar el dinero devuelto; consulte el Refund en el Gateway."),
            "operator_required": _("El Gateway requiere acción del operador para esta devolución."),
            "fiscal_pending": _("El dinero fue devuelto, pero la nota fiscal aún no fue aceptada."),
            "completed": _("La devolución y la coordinación de la nota fiscal están conciliadas."),
            "failed": _("La devolución necesita recuperación y una consulta del estado autoritativo."),
        }.get(self.state, _("Estado de devolución desconocido."))

    def _state_action(self):
        return self._state_action_for(self.state)

    def _state_action_for(self, state):
        return {
            "draft": _("Solicite la devolución y conserve esta misma clave si la red falla."),
            "payment_pending": _("Consulte el Refund nuevamente; no cree otra devolución."),
            "payment_succeeded": _("Espere la aceptación fiscal y luego adjunte la nota."),
            "payment_unknown": _("Consulte el Refund antes de reintentar con la misma clave."),
            "operator_required": _("Revise la capacidad del proveedor y resuelva el Refund en el Gateway."),
            "fiscal_pending": _("Procese la nota fiscal y adjunte su referencia cuando sea aceptada."),
            "failed": _("Consulte el Refund y reintente esta coordinación durable."),
        }.get(state, "")

    def _safe_projection(self):
        self.ensure_one()
        return {
            "refundId": self.refund_id,
            "state": self.state,
            "paymentId": self.payment_id,
            "allocationIds": self.allocation_ids.mapped("allocation_id"),
            "amount": {"currency": self.currency_id.name, "minorUnits": _minor_units(self.amount, self.currency_id)},
            "kind": self.kind,
            "paymentRefundStatus": self.payment_refund_status,
            "providerOutcome": {
                "status": self.provider_status or "not_attempted",
                "reference": self.provider_reference,
                "message": self.provider_message,
            },
            "fiscalStatus": self.fiscal_status,
            "fiscalDocumentId": self.fiscal_document_id,
            "fiscalReference": self.fiscal_reference,
            "refundMoveId": self.refund_move_id.id or False,
            "canRetry": self.state in ("draft", "failed", "payment_unknown", "payment_declined"),
            "canAttachFiscal": bool(self.refund_id and self.fiscal_status != "accepted"),
            "message": self.last_error_message or self._state_message(),
            "action": self.action or self._state_action(),
        }

    @api.model
    def _create_for_attempt(self, attempt, amount, *, reference=None, allocation_ids=None):
        """Reserve one refund before making any network call.

        The row, source coordinate, and idempotency key are committed by Odoo first. The
        Gateway then owns the payment refund state; Odoo never assumes that a POST succeeded
        when its response was lost.
        """
        attempt.ensure_one()
        attempt._lock_row()
        if attempt.state != "succeeded" or not attempt.payment_id:
            raise UserError(_("Solo se puede devolver un Checkout Payment capturado y conciliado."))
        if not attempt.allocation_ids:
            raise UserError(_("El Checkout Payment no tiene asignaciones capturadas para devolver."))
        currency = attempt.currency_id
        amount = Decimal(str(amount)).quantize(Decimal(1).scaleb(-currency.decimal_places), rounding=ROUND_HALF_UP)
        captured = sum((Decimal(str(row.amount)) for row in attempt.allocation_ids), Decimal("0"))
        reserved = sum(
            (Decimal(str(row.amount)) for row in self.search([
                ("payment_id", "=", attempt.payment_id),
                # A locally failed create can still have reached the Gateway. Keep its
                # amount reserved until the same durable row is reconciled or declined.
                ("state", "!=", "payment_declined"),
            ])),
            Decimal("0"),
        )
        remaining = captured - reserved
        if amount <= 0 or amount > remaining:
            raise ValidationError(_("El importe de devolución supera el saldo capturado disponible."))

        requested = attempt.allocation_ids
        if allocation_ids:
            requested = self.env["pos_timbro.checkout_allocation"].browse(allocation_ids).exists()
            if requested - attempt.allocation_ids:
                raise ValidationError(_("La asignación Checkout no pertenece al Payment original."))
        elif amount < captured:
            selected = self.env["pos_timbro.checkout_allocation"]
            covered = Decimal("0")
            for allocation in attempt.allocation_ids.sorted("id"):
                selected |= allocation
                covered += Decimal(str(allocation.amount))
                if covered >= amount:
                    break
            requested = selected

        sequence = self.search_count([("attempt_id", "=", attempt.id)]) + 1
        coordinate = {
            "attempt": attempt.id,
            "payment": attempt.payment_id,
            "amount": str(amount),
            "sequence": sequence,
        }
        fingerprint = _digest(coordinate)
        source_id = f"{attempt.source_id}:refund"
        source_version = f"{attempt.source_version}:refund:{sequence}:{fingerprint[:12]}"
        key = f"odoo-pos-refund-{attempt.company_id.id}-{attempt.id}-{sequence}-{fingerprint[:20]}"
        reference = reference or f"{attempt.sale_json.get('reference') or attempt.order_id.name}-refund-{sequence}"
        request = {
            "paymentId": attempt.payment_id,
            "source": {"id": source_id, "version": source_version},
            "reference": reference[:128],
            "amount": {"currency": currency.name, "minorUnits": _minor_units(amount, currency)},
        }
        refund = self.create({
            "order_id": attempt.order_id.id,
            "attempt_id": attempt.id,
            "payment_id": attempt.payment_id,
            "allocation_ids": [(6, 0, requested.ids)],
            "allocation_id": requested[:1].id or False,
            "amount": amount,
            "kind": "full" if amount == remaining else "partial",
            "reference": reference[:128],
            "source_id": source_id,
            "source_version": source_version,
            "idempotency_key": key,
            "request_json": request,
            "state": "draft",
            "payment_refund_status": "not_attempted",
            "fiscal_status": "not_requested",
            "action": _("Solicite la devolución y conserve esta misma clave si la red falla."),
        })
        return refund

    def _client(self):
        return self.order_id.config_id._checkout_client()

    def _find_existing_refund(self, client):
        cursor = None
        for _index in range(10):
            page = client.list_refunds(payment_id=self.payment_id, cursor=cursor, limit=50)
            for resource in page.get("data") or []:
                source = resource.get("source") or {}
                if source.get("id") == self.source_id and source.get("version") == self.source_version:
                    return resource
            next_cursor = page.get("nextCursor")
            if not next_cursor or next_cursor == cursor:
                break
            cursor = next_cursor
        return None

    def _refresh_from_refund(self, resource):
        self.ensure_one()
        provider = resource.get("providerOutcome") or {}
        fiscal = resource.get("fiscalCoordination") or {}
        payment_status = resource.get("status") or provider.get("status") or "unknown"
        values = {
            "refund_projection": resource,
            "refund_id": resource.get("id") or self.refund_id,
            "payment_refund_status": payment_status,
            "provider_status": provider.get("status") or payment_status,
            "provider_reference": provider.get("reference"),
            "provider_message": provider.get("message"),
            "fiscal_status": fiscal.get("status") or self.fiscal_status,
            "fiscal_document_id": fiscal.get("fiscalDocumentId") or self.fiscal_document_id,
            "fiscal_reference": fiscal.get("reference") or self.fiscal_reference,
            "last_attempt_at": fields.Datetime.now(),
            "last_error_message": False,
        }
        fiscal_status = values["fiscal_status"]
        if payment_status in ("pending", "processing"):
            next_state = "payment_pending"
        elif payment_status == "succeeded":
            next_state = "completed" if fiscal_status == "accepted" and self.refund_move_id else "payment_succeeded"
        elif payment_status == "declined":
            next_state = "payment_declined"
        elif payment_status == "operator_required":
            next_state = "operator_required"
        else:
            next_state = "payment_unknown"
        values.update({
            "state": next_state,
            "action": (
                provider.get("message")
                if next_state == "operator_required"
                else self._state_action_for(next_state)
            ),
        })
        self.write(values)
        return resource

    def _ensure_refund_move(self):
        """Create one Odoo credit note and post it only when the original fiscal operation is accepted."""
        self.ensure_one()
        if self.refund_move_id:
            move = self.refund_move_id
            if (
                move.state == "draft"
                and self.original_move_id.timbro_operation_status in {"accepted", "accepted_with_findings"}
            ):
                move.action_post()
            return move
        original = self.original_move_id
        if not original or original.state != "posted":
            raise UserError(_("La factura original debe estar contabilizada antes de crear la nota de crédito."))
        document_type = self.env["l10n_latam.document.type"].search([
            ("country_id.code", "=", "DO"), ("code", "=", "34"), ("internal_type", "=", "credit_note"),
        ], limit=1)
        if not document_type:
            raise UserError(_("No existe el tipo de documento dominicano E34 para la devolución."))
        move = original._reverse_moves([{
            "ref": self.reference,
            "invoice_date": fields.Date.context_today(self),
            "l10n_latam_document_type_id": document_type.id,
        }])
        ratio = Decimal(str(self.amount)) / Decimal(str(original.amount_total or 1))
        if self.kind == "partial":
            for line in move.invoice_line_ids.filtered(lambda candidate: candidate.display_type == "product"):
                line.with_context(check_move_validity=False).write({
                    "quantity": abs(line.quantity) * float(ratio),
                })
            move.with_context(check_move_validity=False)._sync_dynamic_lines({"records": move.line_ids})
        move.sudo().with_context(l10n_do_timbro_internal_projection=True).write({
            "l10n_latam_document_type_id": document_type.id,
            "timbro_adjustment_correction": "cancel" if self.kind == "full" else "correct_amounts",
            "timbro_adjustment_reason": self.reference,
            "timbro_source_id": f"{self.source_id}:move",
            "timbro_source_version": self.source_version,
        })
        if original.timbro_operation_status in {"accepted", "accepted_with_findings"} and move.state == "draft":
            move.action_post()
        self.write({
            "refund_move_id": move.id,
            "fiscal_status": self.fiscal_status if self.fiscal_status == "accepted" else "pending",
            "state": "completed" if self.fiscal_status == "accepted" else "fiscal_pending",
            "completed_at": fields.Datetime.now() if self.fiscal_status == "accepted" else False,
            "action": (
                False
                if self.fiscal_status == "accepted"
                else _("La nota de crédito está pendiente de aceptación fiscal.")
            ),
        })
        return move

    def action_process(self):
        self.ensure_one()
        self._lock_row()
        if self.state in REFUND_TERMINAL_STATES and self.refund_id:
            return self._safe_projection()
        now = fields.Datetime.now()
        if self.lease_until and self.lease_until > now and self.last_attempt_at and self.last_attempt_at != now:
            return self._safe_projection()
        self.write({
            "lease_until": now + timedelta(minutes=REFUND_LEASE_MINUTES),
            "last_attempt_at": now,
            "state": "requesting",
        })
        try:
            client = self._client()
            resource = None
            if self.refund_id:
                resource = client.get_refund(self.refund_id)
            else:
                resource = self._find_existing_refund(client)
                resource = resource or client.create_refund(self.request_json, self.idempotency_key)
                if resource.get("id"):
                    self.write({"refund_id": resource["id"]})
                resource = client.get_refund(resource["id"]) if resource.get("id") else resource
            self._refresh_from_refund(resource)
            if self.payment_refund_status == "succeeded":
                with self.env.cr.savepoint():
                    self._ensure_refund_move()
        except Exception as error:
            _logger.warning(
                "Checkout refund %s needs recovery: %s",
                self.id,
                getattr(error, "code", type(error).__name__),
            )
            self.write({
                "state": "failed",
                "retry_count": self.retry_count + 1,
                "last_error_code": getattr(error, "code", "refund_error"),
                "last_error_message": str(error),
                "action": getattr(
                    error,
                    "action",
                    _("Consulte el Refund en el Gateway y reintente con la misma clave."),
                ),
            })
        finally:
            self.write({"lease_until": False})
        return self._safe_projection()

    def action_attach_fiscal_coordination(self, fiscal_document_id, reference):
        """Attach an accepted external fiscal note; this never changes payment_refund_status."""
        self.ensure_one()
        self._lock_row()
        if not self.refund_id:
            raise UserError(_("Consulte primero el Refund antes de coordinar la nota fiscal."))
        if not fiscal_document_id or not reference:
            raise ValidationError(_("La nota fiscal requiere un identificador y una referencia."))
        key = f"{self.idempotency_key}-fiscal"
        try:
            resource = self._client().attach_refund_fiscal_coordination(
                self.refund_id,
                {"fiscalDocumentId": fiscal_document_id, "reference": reference},
                key,
            )
            self._refresh_from_refund(resource)
            if self.payment_refund_status == "succeeded" and self.fiscal_status == "accepted":
                self.write({"state": "completed", "completed_at": fields.Datetime.now(), "action": False})
        except Exception as error:
            self.write({
                "state": "failed",
                "retry_count": self.retry_count + 1,
                "last_error_code": getattr(error, "code", "fiscal_coordination_error"),
                "last_error_message": str(error),
                "action": getattr(error, "action", _("Reintente la coordinación fiscal con la misma clave.")),
            })
        return self._safe_projection()

    @api.model
    def cron_recover(self, limit=50):
        rows = self.sudo().search([
            ("state", "in", ("draft", "requesting", "payment_pending", "payment_unknown", "failed", "fiscal_pending")),
            "|", ("lease_until", "=", False), ("lease_until", "<", fields.Datetime.now()),
        ], limit=limit, order="last_attempt_at asc, id asc")
        for row in rows:
            try:
                row.action_process()
            except Exception:
                _logger.exception("Unhandled Checkout refund recovery failure for row %s", row.id)
        return True
