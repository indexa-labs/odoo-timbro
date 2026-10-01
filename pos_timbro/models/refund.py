# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Durable POS refund coordination for the server-owned Checkout boundary."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import uuid
from datetime import timedelta
from decimal import ROUND_HALF_UP, Decimal

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)
REFUND_LEASE_MINUTES = 5
REFUND_TERMINAL_STATES = ("completed", "payment_declined", "blocked")


def _digest(value):
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str).encode()
    return hashlib.sha256(encoded).hexdigest()


def _minor_units(amount, currency):
    quantum = Decimal("1")
    value = (Decimal(str(amount)) * (Decimal(10) ** currency.decimal_places)).quantize(
        quantum,
        rounding=ROUND_HALF_UP,
    )
    return int(value)


def _decimal_money(value, currency, *, translate, field_name="Refund amount"):
    if not isinstance(value, dict) or value.get("currency") != currency.name:
        raise ValidationError(translate(f"The Gateway returned an invalid {field_name} currency."))
    raw = value.get("value")
    if not isinstance(raw, str) or not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.[0-9]+)?", raw):
        raise ValidationError(translate(f"The Gateway returned an invalid {field_name}."))
    try:
        amount = Decimal(raw)
    except Exception as error:
        raise ValidationError(translate(f"The Gateway returned an invalid {field_name}.")) from error
    if not amount.is_finite() or amount < 0 or len(raw.partition(".")[2]) > currency.decimal_places:
        raise ValidationError(translate(f"The Gateway returned an invalid {field_name}."))
    return _minor_units(amount, currency)


def _source_reference(source):
    encoded = json.dumps(
        {"id": source["id"], "version": source["version"]},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return "source_" + hashlib.sha256(encoded).hexdigest()


class CheckoutRefund(models.Model):
    _name = "pos_timbro.checkout_refund"
    _description = "Devolución POS de Timbro Checkout"
    _order = "id desc"
    _check_company_auto = True

    name = fields.Char(
        default=lambda self: f"Refund {uuid.uuid4().hex[:12]}",
        readonly=True,
        copy=False,
        index=True,
    )
    order_id = fields.Many2one(
        "pos.order",
        required=True,
        ondelete="restrict",
        index=True,
        copy=False,
        check_company=True,
    )
    company_id = fields.Many2one(related="order_id.company_id", store=True, readonly=True, index=True)
    original_move_id = fields.Many2one(
        "account.move",
        related="order_id.account_move",
        store=True,
        readonly=True,
        index=True,
    )
    attempt_id = fields.Many2one(
        "pos_timbro.checkout_attempt",
        required=True,
        ondelete="restrict",
        index=True,
        copy=False,
        check_company=True,
    )
    payment_id = fields.Char(string="Pago Checkout", required=True, readonly=True, copy=False, index=True)
    allocation_ids = fields.Many2many(
        "pos_timbro.checkout_allocation",
        "pos_timbro_refund_allocation_rel",
        "refund_id",
        "allocation_id",
        string="Asignaciones autoritativas de Checkout",
        readonly=True,
        copy=False,
        check_company=True,
    )
    allocation_amounts = fields.Json(
        string="Importes de asignaciones autoritativas",
        default=list,
        readonly=True,
        copy=False,
    )
    refund_order_id = fields.Many2one(
        "pos.order",
        string="Orden POS nativa de devolución",
        readonly=True,
        copy=False,
        index=True,
        ondelete="restrict",
        check_company=True,
    )
    refund_move_id = fields.Many2one(
        "account.move",
        string="Movimiento de devolución de Odoo",
        readonly=True,
        copy=False,
        index=True,
        ondelete="restrict",
        check_company=True,
    )
    currency_id = fields.Many2one(related="attempt_id.currency_id", store=True, readonly=True)
    amount = fields.Monetary(currency_field="currency_id", required=True, readonly=True, copy=False)
    kind = fields.Selection(
        [("partial", "Parcial"), ("full", "Total")],
        required=True,
        readonly=True,
        copy=False,
    )
    fiscal_required = fields.Boolean(
        string="Requiere nota fiscal E34",
        default=True,
        readonly=True,
        copy=False,
        help="Una devolución que contiene solo dinero no fiscal nunca se envía como nota E34.",
    )
    reference = fields.Char(required=True, readonly=True, copy=False)
    source_id = fields.Char(required=True, readonly=True, copy=False, index=True)
    source_version = fields.Char(required=True, readonly=True, copy=False)
    idempotency_key = fields.Char(required=True, readonly=True, copy=False, index=True)
    request_json = fields.Json(required=True, readonly=True, copy=False)
    refund_id = fields.Char(string="Devolución del Gateway", readonly=True, copy=False, index=True)
    refund_projection = fields.Json(readonly=True, copy=False)
    payment_refund_status = fields.Selection(
        [
            ("not_attempted", "No solicitado"),
            ("pending", "Pendiente"),
            ("processing", "Procesando"),
            ("verifying", "Verificando"),
            ("succeeded", "Dinero devuelto"),
            ("declined", "Rechazado"),
            ("unknown", "Resultado desconocido"),
            ("operator_required", "Requiere operador"),
        ],
        default="not_attempted",
        required=True,
        readonly=True,
        copy=False,
        index=True,
    )
    provider_status = fields.Selection(
        [
            ("not_attempted", "No solicitado"),
            ("pending", "Pendiente"),
            ("succeeded", "Dinero devuelto"),
            ("declined", "Rechazado"),
            ("unknown", "Resultado desconocido"),
            ("operator_required", "Requiere operador"),
        ],
        readonly=True,
        copy=False,
    )
    provider_reference = fields.Char(readonly=True, copy=False)
    provider_message = fields.Text(readonly=True, copy=False)
    provider_reason_code = fields.Char(readonly=True, copy=False, index=True)
    provider_attempt_id = fields.Char(readonly=True, copy=False, index=True)
    fiscal_status = fields.Selection(
        [
            ("not_requested", "No solicitado"),
            ("pending", "Pendiente"),
            ("accepted", "Nota aceptada"),
            ("rejected", "Nota rechazada"),
            ("operator_required", "Requiere operador"),
        ],
        default="not_requested",
        required=True,
        readonly=True,
        copy=False,
        index=True,
    )
    timbro_fiscal_document_id = fields.Char(readonly=True, copy=False, index=True)
    fiscal_e_ncf = fields.Char(readonly=True, copy=False)
    fiscal_accepted_at = fields.Char(
        readonly=True,
        copy=False,
        help="Marca de tiempo RFC 3339 devuelta por Timbro para el E34 aceptado.",
    )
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
            ("blocked", "Bloqueada"),
        ],
        default="draft",
        required=True,
        readonly=True,
        copy=False,
        index=True,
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
    _refund_order_unique = models.Constraint(
        "unique(company_id, refund_order_id)",
        "Una orden POS de devolución solo puede reservar un Refund Checkout.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro", "pos_timbro")
        return super().create(vals_list)

    def _lock_row(self):
        self.ensure_one()
        self.env.cr.execute("SELECT id FROM pos_timbro_checkout_refund WHERE id = %s FOR UPDATE", [self.id])
        self.invalidate_recordset()
        return self

    def _state_message(self):
        return {
            "draft": self.env._("La devolución está reservada y lista para solicitarse."),
            "requesting": self.env._("Estamos solicitando la devolución al Gateway."),
            "payment_pending": self.env._("El resultado del dinero devuelto aún no es final."),
            "payment_succeeded": self.env._("El dinero fue devuelto; la nota fiscal sigue pendiente."),
            "payment_declined": self.env._("El proveedor rechazó la devolución; puede revisar y corregirla."),
            "payment_unknown": self.env._(
                "No se puede confirmar el dinero devuelto; consulte el Refund en el Gateway."
            ),
            "operator_required": self.env._("El Gateway requiere acción del operador para esta devolución."),
            "fiscal_pending": self.env._("El dinero fue devuelto, pero la nota fiscal aún no fue aceptada."),
            "completed": self.env._("La devolución y la coordinación de la nota fiscal están conciliadas."),
            "failed": self.env._("La devolución necesita recuperación y una consulta del estado autoritativo."),
            "blocked": self.env._("La devolución pertenece a una base neutralizada y permanece bloqueada."),
        }.get(self.state, self.env._("Estado de devolución desconocido."))

    def _state_action(self):
        return self._state_action_for(self.state)

    def _state_action_for(self, state):
        return {
            "draft": self.env._("Solicite la devolución y conserve esta misma clave si la red falla."),
            "payment_pending": self.env._("Consulte el Refund nuevamente; no cree otra devolución."),
            "payment_succeeded": self.env._(
                "Espere la aceptación del E34 nativo; la coordinación Gateway se adjunta automáticamente."
            ),
            "payment_unknown": self.env._("Consulte el Refund antes de reintentar con la misma clave."),
            "operator_required": self.env._("Revise la capacidad del proveedor y resuelva el Refund en el Gateway."),
            "fiscal_pending": self.env._(
                "Espere la aceptación del E34 nativo; la coordinación Gateway se reintentará automáticamente."
            ),
            "failed": self.env._("Consulte el Refund y reintente esta coordinación durable."),
            "blocked": self.env._("Reconecte Checkout y cree una devolución nueva en esta instalación si corresponde."),
        }.get(state, "")

    def _safe_projection(self):
        self.ensure_one()
        return {
            "refundId": self.refund_id,
            "state": self.state,
            "paymentId": self.payment_id,
            "allocationIds": self.allocation_ids.mapped("allocation_id"),
            "allocationAmounts": self.allocation_amounts or [],
            "refundOrderId": self.refund_order_id.id or False,
            "amount": {"currency": self.currency_id.name, "minorUnits": _minor_units(self.amount, self.currency_id)},
            "kind": self.kind,
            "paymentRefundStatus": self.payment_refund_status,
            "providerOutcome": {
                "status": self.provider_status or "not_attempted",
                "reference": self.provider_reference,
                "message": self.provider_message,
                "reasonCode": self.provider_reason_code,
                "attemptId": self.provider_attempt_id,
            },
            "fiscalCoordination": {
                "status": self.fiscal_status,
                "timbroFiscalDocumentId": self.timbro_fiscal_document_id,
                "eNcf": self.fiscal_e_ncf,
                "acceptedAt": self.fiscal_accepted_at,
            },
            "refundMoveId": self.refund_move_id.id or False,
            "canRetry": self.state in ("draft", "failed", "payment_unknown", "payment_declined"),
            "canAttachFiscal": bool(
                self.state != "blocked" and self.refund_id and self.fiscal_required and self.fiscal_status != "accepted"
            ),
            "message": self.last_error_message or self._state_message(),
            "action": self.action or self._state_action(),
        }

    def _validate_native_refund_order(self, refund_order):
        """Validate the Community refund order that supplies the E34 source."""
        refund_order.ensure_one()
        original = refund_order.refunded_order_id
        if not refund_order.is_refund or not original:
            raise ValidationError(
                self.env._("La devolución Checkout debe ser una orden POS nativa vinculada a su venta original.")
            )
        if refund_order.state not in ("paid", "done") or not refund_order.account_move:
            raise ValidationError(
                self.env._("La orden de devolución debe estar pagada y tener su nota de crédito POS generada.")
            )
        if refund_order.amount_total >= 0 or refund_order.currency_id.is_zero(refund_order.amount_total):
            raise ValidationError(self.env._("La orden de devolución debe tener un total negativo exacto."))
        if refund_order.account_move.move_type != "out_refund":
            raise ValidationError(self.env._("La orden nativa no generó un account move out_refund."))
        linked_lines = refund_order.lines.filtered("refunded_orderline_id")
        if not linked_lines:
            raise ValidationError(
                self.env._("La orden de devolución no tiene líneas nativas enlazadas a la venta original.")
            )
        tip_lines = linked_lines.filtered(
            lambda line: (
                getattr(line, "timbro_checkout_tip", False)
                or getattr(line.refunded_orderline_id, "timbro_checkout_tip", False)
            )
        )
        fiscal_lines = linked_lines - tip_lines
        direct_source = original._timbro_direct_e32_source_outbox()
        if direct_source:
            expected_reversal = (
                original.account_move
                if original.account_move and original.is_singly_invoiced
                else self.env["account.move"]
            )
            refund_source = refund_order._timbro_pos_source_outbox()
            if (
                original.company_id != refund_order.company_id
                or original.config_id != refund_order.config_id
                or original.currency_id != refund_order.currency_id
                or refund_order.account_move.reversed_entry_id != expected_reversal
                or refund_order.account_move.timbro_pos_fiscal_origin_id != refund_order
                or refund_order.account_move.l10n_latam_document_type_id
                or refund_order.account_move.timbro_source_id
                or self.env["l10n_do_timbro.outbox"]
                .sudo()
                .search_count([("move_id", "=", refund_order.account_move.id)])
                or (fiscal_lines and (not refund_source or refund_order.timbro_document_code != "34"))
                or (not fiscal_lines and (refund_source or refund_order.timbro_document_code == "34"))
                or (
                    refund_source
                    and (
                        refund_source.move_id
                        or refund_source.pos_order_id != refund_order
                        or refund_source.source_id != refund_order.timbro_source_id
                        or refund_source.source_version != refund_order.timbro_source_version
                    )
                )
            ):
                raise ValidationError(
                    self.env._("El reembolso contable debe conservar la única fuente E34 de la devolución POS.")
                )
        else:
            original_move = original.account_move
            if not original_move or original_move.state != "posted":
                raise UserError(
                    self.env._("La venta original debe estar contabilizada antes de reservar la devolución.")
                )
            if original_move.timbro_operation_status not in {"accepted", "accepted_with_findings"}:
                raise UserError(
                    self.env._("La operación fiscal original debe estar aceptada antes de reservar la devolución.")
                )
            if refund_order.account_move.reversed_entry_id != original.account_move:
                raise ValidationError(self.env._("La nota de crédito POS debe enlazar la factura original."))
        for line in linked_lines:
            original_line = line.refunded_orderline_id
            if (
                line.qty >= 0
                or original_line.product_uom_id.compare(
                    original_line.refunded_qty,
                    abs(original_line.qty),
                )
                > 0
            ):
                raise ValidationError(
                    self.env._("La devolución supera la cantidad disponible de una línea de la venta original.")
                )
        return original, fiscal_lines, tip_lines

    def _validate_checkout_tender(self, attempt, refund_order):
        """Require one accounting tender for the one external refund channel."""
        method = refund_order.config_id.checkout_payment_method_id
        payments = refund_order.payment_ids.filtered(lambda payment: not payment.is_change)
        if (
            not method
            or not method.timbro_checkout_dedicated
            or method.type != "bank"
            or method != attempt.config_id.checkout_payment_method_id
            or not payments
            or any(payment.payment_method_id != method for payment in payments)
        ):
            raise ValidationError(
                self.env._(
                    "La devolución Checkout debe pagarse únicamente con el método dedicado de Checkout; "
                    "efectivo y otros terminales se devuelven por su propio canal."
                )
            )

    @api.model
    def _create_for_attempt(self, attempt, refund_order, *, reference=None):
        """Reserve a refund from one native POS refund order before network I/O.

        The native order owns the item quantities, tax IDs, negative exact total, and
        generated ``out_refund`` move. A bare money amount is deliberately rejected so
        item and tax allocation can never be fabricated here.
        """
        attempt.ensure_one()
        if not getattr(refund_order, "_name", None) == "pos.order":
            raise ValidationError(
                self.env._("La reserva requiere una orden POS nativa de devolución; no un importe suelto.")
            )
        refund_order.ensure_one()
        original = refund_order.refunded_order_id
        if original != attempt.order_id:
            raise ValidationError(self.env._("La orden POS no pertenece al Payment Checkout original."))
        if (
            refund_order.company_id != attempt.company_id
            or refund_order.config_id != attempt.config_id
            or refund_order.currency_id != attempt.currency_id
        ):
            raise ValidationError(
                self.env._(
                    "La devolución POS, su configuración y su moneda deben pertenecer a la misma empresa del Payment."
                )
            )
        attempt._lock_row()
        self.env.cr.execute(
            "SELECT id FROM pos_order WHERE id IN %s ORDER BY id FOR UPDATE",
            [tuple((original | refund_order).ids)],
        )
        original.invalidate_recordset()
        refund_order.invalidate_recordset()
        refund_order.lines.invalidate_recordset()
        original.lines.invalidate_recordset()
        original, fiscal_lines, _tip_lines = self._validate_native_refund_order(refund_order)
        existing = self.search(
            [
                ("company_id", "=", attempt.company_id.id),
                ("refund_order_id", "=", refund_order.id),
            ],
            limit=1,
        )
        if existing:
            return existing
        if attempt.state != "succeeded" or not attempt.payment_id:
            raise UserError(self.env._("Solo se puede devolver un Checkout Payment capturado y conciliado."))
        if not attempt.allocation_ids:
            raise UserError(self.env._("El Checkout Payment no tiene asignaciones capturadas para devolver."))
        self._validate_checkout_tender(attempt, refund_order)
        currency = attempt.currency_id
        amount = abs(Decimal(str(refund_order.amount_total))).quantize(
            Decimal(1).scaleb(-currency.decimal_places),
            rounding=ROUND_HALF_UP,
        )
        captured = sum((Decimal(str(row.amount)) for row in attempt.allocation_ids), Decimal("0"))
        reserved = sum(
            (
                Decimal(str(row.amount))
                for row in self.search(
                    [
                        ("payment_id", "=", attempt.payment_id),
                        # A locally failed create can still have reached the Gateway. Keep its
                        # amount reserved until the same durable row is reconciled or declined.
                        ("state", "!=", "payment_declined"),
                    ]
                )
            ),
            Decimal("0"),
        )
        remaining = captured - reserved
        if amount <= 0 or amount > remaining:
            raise ValidationError(self.env._("El importe de devolución supera el saldo capturado disponible."))

        requested = attempt.allocation_ids

        sequence = self.search_count([("attempt_id", "=", attempt.id)]) + 1
        coordinate = {
            "attempt": attempt.id,
            "payment": attempt.payment_id,
            "amount": str(amount),
            "sequence": sequence,
        }
        fingerprint = _digest(coordinate)
        source_id = f"{attempt.source_id}:refund:{refund_order.id}"
        source_version = f"{attempt.source_version}:refund:{sequence}:{fingerprint[:12]}"
        key = f"odoo-pos-refund-{attempt.company_id.id}-{attempt.id}-{sequence}-{fingerprint[:20]}"
        if reference and reference.startswith(("legacy_", "source_")):
            raise ValidationError(self.env._("Los prefijos de referencia reservados solo los genera el conector."))
        refund_reference = reference or _source_reference({"id": source_id, "version": source_version})
        request = {
            "paymentId": attempt.payment_id,
            "source": {"id": source_id, "version": source_version},
            "refundReference": refund_reference[:128],
            "amount": {"currency": currency.name, "value": format(amount, f".{currency.decimal_places}f")},
            "allocationIds": requested.mapped("allocation_id"),
        }
        refund = self.create(
            {
                "order_id": attempt.order_id.id,
                "refund_order_id": refund_order.id,
                "refund_move_id": refund_order.account_move.id,
                "attempt_id": attempt.id,
                "payment_id": attempt.payment_id,
                "allocation_ids": [(6, 0, requested.ids)],
                "allocation_amounts": [],
                "amount": amount,
                "kind": "full" if amount == captured and not reserved else "partial",
                "fiscal_required": bool(fiscal_lines),
                "reference": refund_reference[:128],
                "source_id": source_id,
                "source_version": source_version,
                "idempotency_key": key,
                "request_json": request,
                "state": "draft",
                "payment_refund_status": "not_attempted",
                "fiscal_status": "not_requested",
                "action": (
                    self.env._("Solicite la devolución y conserve esta misma clave si la red falla.")
                    if fiscal_lines
                    else self.env._("El reembolso incluye únicamente dinero no fiscal; no se emitirá una nota E34.")
                ),
            }
        )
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

    def _validate_refund_resource(self, resource):
        """Validate the authoritative Refund identity and allocation ledger."""
        self.ensure_one()
        if not isinstance(resource, dict):
            raise ValidationError(self.env._("Checkout devolvió un Refund inválido."))
        refund_id = resource.get("id")
        if not refund_id or (self.refund_id and refund_id != self.refund_id):
            raise ValidationError(self.env._("Checkout devolvió una identidad de Refund distinta."))
        if resource.get("paymentId") != self.payment_id:
            raise ValidationError(self.env._("Checkout devolvió un Refund para otro Payment."))
        if resource.get("source") != {"id": self.source_id, "version": self.source_version}:
            raise ValidationError(self.env._("Checkout devolvió un Refund para otra coordenada de origen."))
        request = self.request_json or {}
        expected_refund_reference = request.get("refundReference") or _source_reference(
            {"id": self.source_id, "version": self.source_version}
        )
        returned_refund_reference = resource.get("refundReference")
        returned_merchant_reference = resource.get("merchantReference")
        # Existing Gateway Refunds keep their original serialized response while
        # an interrupted Odoo request is being recovered.
        old_response_matches = (
            resource.get("reference") == f"legacy_refund:{refund_id}"
            and resource.get("legacyReference") == self.reference
        )
        if returned_refund_reference is not None:
            references_match = returned_refund_reference == expected_refund_reference
            if self.reference != expected_refund_reference and returned_merchant_reference is not None:
                references_match = references_match and returned_merchant_reference == self.reference
        else:
            references_match = old_response_matches
        if not references_match:
            raise ValidationError(self.env._("Checkout devolvió una referencia de Refund distinta."))

        expected_minor_units = _minor_units(self.amount, self.currency_id)
        if _decimal_money(resource.get("amount"), self.currency_id, translate=self.env._) != expected_minor_units:
            raise ValidationError(self.env._("Checkout devolvió un importe o moneda de Refund distinto."))

        allocation_ids = resource.get("allocationIds")
        allocation_amounts = resource.get("allocationAmounts")
        if (
            not isinstance(allocation_ids, list)
            or not allocation_ids
            or any(not isinstance(allocation_id, str) or not allocation_id for allocation_id in allocation_ids)
        ):
            raise ValidationError(self.env._("Checkout no devolvió las asignaciones autoritativas del Refund."))
        if not isinstance(allocation_amounts, list) or not allocation_amounts:
            raise ValidationError(self.env._("Checkout no devolvió los importes autoritativos por asignación."))
        if len(allocation_ids) != len(set(allocation_ids)):
            raise ValidationError(self.env._("Checkout devolvió asignaciones duplicadas para el Refund."))

        requested_ids = self.request_json.get("allocationIds") or []
        requested_set = set(requested_ids)
        known = {row.allocation_id: row for row in self.attempt_id.allocation_ids}
        normalized_amounts = []
        amount_ids = []
        attributed_minor_units = 0
        for entry in allocation_amounts:
            if not isinstance(entry, dict):
                raise ValidationError(self.env._("Checkout devolvió una atribución de Refund inválida."))
            allocation_id = entry.get("id")
            entry_amount = entry.get("amount") or {}
            if not isinstance(entry_amount, dict):
                raise ValidationError(self.env._("Checkout devolvió un importe por asignación inválido."))
            try:
                minor_units = _decimal_money(entry_amount, self.currency_id, translate=self.env._)
            except ValidationError:
                minor_units = None
            if (
                allocation_id not in known
                or allocation_id not in requested_set
                or not isinstance(minor_units, int)
                or minor_units <= 0
            ):
                raise ValidationError(self.env._("Checkout devolvió una atribución ajena o inválida para el Refund."))
            amount_ids.append(allocation_id)
            attributed_minor_units += minor_units
            normalized_amounts.append(
                {
                    "id": allocation_id,
                    "amount": {
                        "currency": self.currency_id.name,
                        "minorUnits": minor_units,
                    },
                }
            )
        if allocation_ids != amount_ids or len(amount_ids) != len(set(amount_ids)):
            raise ValidationError(self.env._("Las identidades y los importes por asignación del Refund no coinciden."))
        if attributed_minor_units != expected_minor_units:
            raise ValidationError(self.env._("Los importes por asignación no suman el total exacto del Refund."))
        return self.env["pos_timbro.checkout_allocation"].browse(
            [known[allocation_id].id for allocation_id in allocation_ids]
        ), normalized_amounts

    def _migrate_persisted_request(self):
        """Convert a stored pre-rename command before any retry reaches the Gateway."""
        self.ensure_one()
        request = self.request_json
        if isinstance(request, dict) and "refundReference" in request:
            return request
        amount = request.get("amount") if isinstance(request, dict) else None
        if not isinstance(request, dict) or not isinstance(amount, dict):
            return request
        old_minor_unit_command = "minorUnits" in amount
        migrated_amount = amount
        if old_minor_unit_command:
            minor_units = amount.get("minorUnits")
            if isinstance(minor_units, bool) or not isinstance(minor_units, int) or minor_units < 0:
                raise ValidationError(self.env._("La solicitud de Refund guardada no se puede migrar con seguridad."))
            decimal_value = Decimal(minor_units) / (Decimal(10) ** self.currency_id.decimal_places)
            migrated_amount = {
                "currency": self.currency_id.name,
                "value": format(decimal_value, f".{self.currency_id.decimal_places}f"),
            }
        source = request.get("source") or {"id": self.source_id, "version": self.source_version}
        source_reference = _source_reference(source)
        old_reference = request.get("reference")
        refund_reference = source_reference if old_minor_unit_command else old_reference or source_reference
        migrated = {
            **request,
            "refundReference": refund_reference,
            "amount": migrated_amount,
        }
        migrated.pop("reference", None)
        if migrated != request:
            self.write({"request_json": migrated})
        return migrated

    def _refresh_from_refund(self, resource):
        self.ensure_one()
        allocations, allocation_amounts = self._validate_refund_resource(resource)
        provider = resource.get("providerOutcome") or {}
        fiscal = resource.get("fiscalCoordination") or {}
        if not isinstance(provider, dict) or not isinstance(fiscal, dict):
            raise ValidationError(self.env._("Checkout devolvió estados de Refund inválidos."))
        payment_status = resource.get("status") or provider.get("status") or "unknown"
        fiscal_status = fiscal.get("status") or self.fiscal_status
        if payment_status not in {
            "pending",
            "processing",
            "verifying",
            "succeeded",
            "declined",
            "unknown",
            "operator_required",
        }:
            raise ValidationError(self.env._("Checkout devolvió un estado de Refund desconocido."))
        provider_status = provider.get("status") or payment_status
        if provider_status not in {
            "not_attempted",
            "pending",
            "succeeded",
            "declined",
            "unknown",
            "operator_required",
        }:
            raise ValidationError(self.env._("Checkout devolvió un estado de proveedor desconocido."))
        if fiscal_status not in {
            "not_requested",
            "pending",
            "accepted",
            "rejected",
            "operator_required",
        }:
            raise ValidationError(self.env._("Checkout devolvió un estado de coordinación fiscal desconocido."))
        returned_fiscal_identity = (
            fiscal.get("timbroFiscalDocumentId"),
            fiscal.get("eNcf"),
            fiscal.get("acceptedAt"),
        )
        if fiscal_status == "accepted" and not all(returned_fiscal_identity):
            raise ValidationError(
                self.env._(
                    "El Gateway marcó la coordinación fiscal como aceptada sin la identidad, "
                    "el e-NCF y la fecha de aceptación de Timbro."
                )
            )
        if self.fiscal_status == "accepted" and fiscal_status != "accepted":
            raise ValidationError(
                self.env._("El Gateway intentó reemplazar una coordinación fiscal ya aceptada con un estado distinto.")
            )
        for stored, returned, label in (
            (self.timbro_fiscal_document_id, returned_fiscal_identity[0], self.env._("identidad fiscal")),
            (self.fiscal_e_ncf, returned_fiscal_identity[1], self.env._("e-NCF")),
            (self.fiscal_accepted_at, returned_fiscal_identity[2], self.env._("fecha de aceptación")),
        ):
            if stored and returned and stored != returned:
                raise ValidationError(
                    self.env._(
                        "El Gateway devolvió una %(field)s distinta para una coordinación fiscal inmutable.",
                        field=label,
                    )
                )
        returned_provider_attempt_id = provider.get("attemptId")
        if (
            self.provider_attempt_id
            and returned_provider_attempt_id
            and self.provider_attempt_id != returned_provider_attempt_id
        ):
            raise ValidationError(
                self.env._("Checkout devolvió una identidad de intento de proveedor distinta para el mismo Refund.")
            )
        values = {
            "refund_projection": resource,
            "refund_id": resource.get("id") or self.refund_id,
            "allocation_ids": [(6, 0, allocations.ids)],
            "allocation_amounts": allocation_amounts,
            "payment_refund_status": payment_status,
            "provider_status": provider_status,
            "provider_reference": provider.get("reference"),
            "provider_message": provider.get("message"),
            "provider_reason_code": provider.get("reasonCode"),
            "provider_attempt_id": returned_provider_attempt_id or self.provider_attempt_id,
            "fiscal_status": fiscal_status,
            "timbro_fiscal_document_id": returned_fiscal_identity[0] or self.timbro_fiscal_document_id,
            "fiscal_e_ncf": returned_fiscal_identity[1] or self.fiscal_e_ncf,
            "fiscal_accepted_at": returned_fiscal_identity[2] or self.fiscal_accepted_at,
            "last_attempt_at": fields.Datetime.now(),
            "last_error_message": False,
        }
        if payment_status in ("pending", "processing"):
            next_state = "payment_pending"
        elif payment_status == "succeeded":
            next_state = (
                "completed"
                if self.refund_move_id and (not self.fiscal_required or fiscal_status == "accepted")
                else "payment_succeeded"
            )
        elif payment_status == "declined":
            next_state = "payment_declined"
        elif payment_status == "operator_required":
            next_state = "operator_required"
        else:
            next_state = "payment_unknown"
        values.update(
            {
                "state": next_state,
                "action": (
                    provider.get("message") if next_state == "operator_required" else self._state_action_for(next_state)
                ),
            }
        )
        self.write(values)
        return resource

    def _ensure_refund_move(self):
        """Use the native POS-generated E34 move; never synthesize quantities from money."""
        self.ensure_one()
        refund_order = self.refund_order_id
        if not refund_order:
            raise UserError(self.env._("La devolución no está enlazada a una orden POS nativa."))
        _original, fiscal_lines, _tip_lines = self._validate_native_refund_order(refund_order)
        move = refund_order.account_move
        if move.move_type != "out_refund":
            raise ValidationError(self.env._("La devolución POS debe generar un account move out_refund."))
        self.env.cr.execute("SELECT id FROM account_move WHERE id = %s FOR UPDATE", [move.id])
        move.invalidate_recordset()
        direct_source = _original._timbro_direct_e32_source_outbox()
        if direct_source and fiscal_lines:
            if (
                move.state != "posted"
                or move.timbro_pos_fiscal_origin_id != refund_order
                or move.l10n_latam_document_type_id
            ):
                raise ValidationError(
                    self.env._("El crédito contable de una devolución E34 debe estar contabilizado sin otro emisor.")
                )
        elif fiscal_lines and move.state != "posted":
            move.with_context(l10n_do_timbro_internal_projection=True).write(
                {
                    "timbro_adjustment_correction": refund_order._timbro_refund_correction_kind(),
                    "timbro_adjustment_reason": self.reference,
                }
            )
            move.action_post()
        elif not fiscal_lines:
            self.write(
                {
                    "fiscal_required": False,
                    "fiscal_status": "not_requested",
                    "state": "completed" if self.payment_refund_status == "succeeded" else self.state,
                    "completed_at": fields.Datetime.now() if self.payment_refund_status == "succeeded" else False,
                    "action": False
                    if self.payment_refund_status == "succeeded"
                    else self.env._("El reembolso incluye únicamente dinero no fiscal; no se emite una nota E34."),
                }
            )
        self.write(
            {
                "refund_move_id": move.id,
                "fiscal_status": self.fiscal_status
                if self.fiscal_status == "accepted"
                else ("pending" if self.fiscal_required else "not_requested"),
                "state": (
                    "completed"
                    if self.payment_refund_status == "succeeded"
                    and (not self.fiscal_required or self.fiscal_status == "accepted")
                    else "fiscal_pending"
                    if self.fiscal_required and self.payment_refund_status == "succeeded"
                    else self.state
                ),
                "completed_at": fields.Datetime.now()
                if self.payment_refund_status == "succeeded"
                and (not self.fiscal_required or self.fiscal_status == "accepted")
                else False,
                "action": (
                    False
                    if self.fiscal_status == "accepted"
                    else self.env._("La nota E34 nativa está pendiente de aceptación fiscal.")
                    if self.fiscal_required
                    else self.env._("El dinero no fiscal fue devuelto sin emitir una nota E34.")
                ),
            }
        )
        return move

    def _fiscal_coordination_payload(self):
        self.ensure_one()
        refund_order = self.refund_order_id
        direct_source = (
            refund_order.refunded_order_id._timbro_direct_e32_source_outbox()
            if refund_order and refund_order.refunded_order_id
            else False
        )
        projection = refund_order if direct_source else self.refund_move_id
        if not projection or projection.timbro_operation_status not in {"accepted", "accepted_with_findings"}:
            return None
        if not all((projection.timbro_operation_id, projection.timbro_fiscal_number, projection.timbro_accepted_at)):
            raise ValidationError(
                self.env._(
                    "La nota E34 aceptada no tiene todavía la identidad, el e-NCF y la fecha "
                    "de aceptación autoritativos de Timbro."
                )
            )
        return {
            "timbroFiscalDocumentId": projection.timbro_operation_id,
            "eNcf": projection.timbro_fiscal_number,
            "acceptedAt": projection.timbro_accepted_at,
        }

    def _auto_attach_fiscal_coordination(self):
        """Attach once, after Odoo reports accepted E34; provider state remains separate."""
        self.ensure_one()
        if not self.fiscal_required or not self.refund_id or self.fiscal_status == "accepted":
            return self
        payload = self._fiscal_coordination_payload()
        if not payload:
            return self
        resource = self._client().attach_refund_fiscal_coordination(
            self.refund_id,
            payload,
            f"{self.idempotency_key}-fiscal",
        )
        self._refresh_from_refund(resource)
        return self

    def action_process(self):
        self.ensure_one()
        self._lock_row()
        if self.state == "blocked" or (self.state in REFUND_TERMINAL_STATES and self.refund_id):
            return self._safe_projection()
        now = fields.Datetime.now()
        if self.lease_until and self.lease_until > now and self.last_attempt_at and self.last_attempt_at != now:
            return self._safe_projection()
        self.write(
            {
                "lease_until": now + timedelta(minutes=REFUND_LEASE_MINUTES),
                "last_attempt_at": now,
                "state": "requesting",
            }
        )
        try:
            client = self._client()
            self._migrate_persisted_request()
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
                    self._auto_attach_fiscal_coordination()
        except Exception as error:
            _logger.warning(
                "Checkout refund %s needs recovery: %s",
                self.id,
                getattr(error, "code", type(error).__name__),
            )
            self.write(
                {
                    "state": "failed",
                    "retry_count": self.retry_count + 1,
                    "last_error_code": getattr(error, "code", "refund_error"),
                    "last_error_message": str(error),
                    "action": getattr(
                        error,
                        "action",
                        self.env._("Consulte el Refund en el Gateway y reintente con la misma clave."),
                    ),
                }
            )
        finally:
            self.write({"lease_until": False})
        return self._safe_projection()

    def action_attach_fiscal_coordination(self):
        """Retry automatic attachment after Odoo accepts the native E34 operation."""
        self.ensure_one()
        self._lock_row()
        if self.state == "blocked":
            return self._safe_projection()
        try:
            self._auto_attach_fiscal_coordination()
        except Exception as error:
            self.write(
                {
                    "state": "failed",
                    "retry_count": self.retry_count + 1,
                    "last_error_code": getattr(error, "code", "fiscal_coordination_error"),
                    "last_error_message": str(error),
                    "action": getattr(
                        error, "action", self.env._("Espere la aceptación E34 y reintente con la misma clave.")
                    ),
                }
            )
        return self._safe_projection()

    @api.private
    @api.model
    def cron_recover(self, limit=50):
        rows = self.sudo().search(
            [
                (
                    "state",
                    "in",
                    ("draft", "requesting", "payment_pending", "payment_unknown", "failed", "fiscal_pending"),
                ),
                "|",
                ("lease_until", "=", False),
                ("lease_until", "<", fields.Datetime.now()),
            ],
            limit=limit,
            order="last_attempt_at asc, id asc",
        )
        for row in rows:
            try:
                row.action_process()
            except Exception:
                _logger.exception("Unhandled Checkout refund recovery failure for row %s", row.id)
        return True
