# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import json

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain

from .checkout_mapping import dgii_payment_method_for_summary
from .payment_projection import (
    PaymentProjectionError,
    reconciled_fiscal_payment_allocations,
)


class AccountMove(models.Model):
    _inherit = "account.move"

    timbro_pos_fiscal_origin_id = fields.Many2one(
        "pos.order",
        string="Origen fiscal POS",
        readonly=True,
        copy=False,
        index=True,
        ondelete="restrict",
        check_company=True,
    )

    _timbro_pos_fiscal_origin_unique = models.Constraint(
        "UNIQUE(timbro_pos_fiscal_origin_id)",
        "Una operación fiscal POS solo puede enlazarse a una factura tardía.",
    )

    timbro_checkout_fiscal_recipient = fields.Json(
        string="Destinatario fiscal retenido por Checkout",
        readonly=True,
        copy=False,
        help="Selección fiscal validada antes del pago; se conserva separada del contacto comercial de Odoo.",
    )

    def _timbro_requires_posting_readiness(self):
        return not self.sudo().pos_order_ids and super()._timbro_requires_posting_readiness()

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            origin_id = vals.get("timbro_pos_fiscal_origin_id")
            if not origin_id:
                continue
            if not self.env.su or not self.env.context.get("linked_to_pos"):
                raise AccessError(self.env._("Solo el flujo nativo de facturación POS puede enlazar el origen fiscal."))
            if not isinstance(origin_id, int):
                raise ValidationError(self.env._("El origen fiscal POS debe ser una orden POS existente."))
            origin = self.env["pos.order"].browse(origin_id).with_user(self.env.uid).exists()
            origin.check_access("read")
            origin.check_access("write")
            move_company_id = vals.get("company_id") or self.env.company.id
            source = origin._timbro_pos_source_outbox()
            if vals.get("move_type") == "out_invoice":
                if (
                    origin.company_id.id != move_company_id
                    or origin.state not in {"paid", "done"}
                    or origin.is_singly_invoiced
                    or origin.is_refund
                    or origin.timbro_document_code != "32"
                    or not source
                    or source.company_id != origin.company_id
                    or source.pos_order_id != origin
                    or source.move_id
                    or source.source_id != origin.timbro_source_id
                    or source.source_version != origin.timbro_source_version
                ):
                    raise ValidationError(
                        self.env._(
                            "La factura tardía requiere el origen E32 directo de este pedido POS y la misma empresa."
                        )
                    )
            elif vals.get("move_type") == "out_refund" and origin.is_refund:
                original = origin.refunded_order_id
                original_source = original._timbro_direct_e32_source_outbox() if original else False
                refund_snapshot = origin._timbro_direct_refund_snapshot()
                expected_reversal = (
                    original.account_move.id
                    if original and original.account_move and original.is_singly_invoiced
                    else False
                )
                source_request = {}
                if source:
                    try:
                        source_request = json.loads(source.payload_json)
                    except (TypeError, ValueError):
                        source_request = {}
                    if not isinstance(source_request, dict):
                        source_request = {}
                if (
                    origin.company_id.id != move_company_id
                    or origin.state not in {"paid", "done"}
                    or not original_source
                    or (refund_snapshot and origin.timbro_document_code != "34")
                    or (refund_snapshot and not source)
                    or (not refund_snapshot and (source or origin.timbro_document_code == "34"))
                    or (
                        source
                        and (
                            source.company_id != origin.company_id
                            or source.pos_order_id != origin
                            or source.move_id
                            or source.source_id != origin.timbro_source_id
                            or source.source_version != origin.timbro_source_version
                            or source_request.get("type") != "E34"
                            or source_request.get("modificationCode") != "3"
                            or source_request.get("originalInvoiceId") != original_source.operation_id
                            or source_request.get("invoiceReference") != source.source_id
                            or source_request.get("source")
                            != {"id": source.source_id, "version": source.source_version}
                        )
                    )
                    or vals.get("l10n_latam_document_type_id")
                    or (vals.get("reversed_entry_id") or False) != expected_reversal
                ):
                    raise ValidationError(
                        self.env._(
                            "El crédito POS debe quedar enlazado a la devolución nativa y no puede emitir otra "
                            "fuente fiscal."
                        )
                    )
            else:
                raise ValidationError(self.env._("El origen fiscal POS no admite este tipo de movimiento contable."))
        return super().create(vals_list)

    def write(self, vals):
        if "timbro_pos_fiscal_origin_id" in vals:
            raise AccessError(self.env._("El origen fiscal POS de una factura no se puede cambiar."))
        return super().write(vals)

    def _timbro_is_pos_session_aggregate(self):
        self.ensure_one()
        return bool(self.pos_session_sales_id or self.pos_session_refunds_id or self.pos_session_correction_id)

    def _timbro_is_pos_accounting_only(self):
        self.ensure_one()
        return (
            self._timbro_is_pos_session_aggregate()
            or bool(self.timbro_pos_fiscal_origin_id)
            or bool(self.reversed_pos_order_id)
        )

    @api.depends(
        "journal_id",
        "move_type",
        "pos_session_sales_id",
        "pos_session_refunds_id",
        "pos_session_correction_id",
        "timbro_pos_fiscal_origin_id",
        "reversed_pos_order_id",
    )
    def _compute_l10n_latam_use_documents(self):
        result = super()._compute_l10n_latam_use_documents()
        for move in self:
            if move._timbro_is_pos_accounting_only():
                move.l10n_latam_use_documents = False
        return result

    @api.model
    def _search_l10n_latam_use_documents(self, operator, value):
        if operator not in {"=", "!="}:
            return NotImplemented
        pos_accounting = Domain.OR(
            [
                Domain("pos_session_sales_id", "!=", False),
                Domain("pos_session_refunds_id", "!=", False),
                Domain("pos_session_correction_id", "!=", False),
                Domain("timbro_pos_fiscal_origin_id", "!=", False),
                Domain("reversed_pos_order_id", "!=", False),
            ]
        )
        expected_value = bool(value) if operator == "=" else not bool(value)
        if expected_value:
            return Domain.AND(
                [
                    Domain("journal_id.l10n_latam_use_documents", "=", True),
                    Domain("move_type", "!=", "in_receipt"),
                    ~pos_accounting,
                ]
            )
        return Domain.OR(
            [
                Domain("journal_id.l10n_latam_use_documents", "=", False),
                Domain("move_type", "=", "in_receipt"),
                pos_accounting,
            ]
        )

    @api.depends(
        "l10n_latam_available_document_type_ids",
        "pos_session_sales_id",
        "pos_session_refunds_id",
        "pos_session_correction_id",
        "timbro_pos_fiscal_origin_id",
        "reversed_pos_order_id",
    )
    def _compute_l10n_latam_document_type(self):
        result = super()._compute_l10n_latam_document_type()
        for move in self:
            if move._timbro_is_pos_accounting_only():
                move.l10n_latam_document_type_id = False
        return result

    def _timbro_is_supported_document(self):
        self.ensure_one()
        if self._timbro_is_pos_accounting_only():
            return False
        return super()._timbro_is_supported_document()

    def _l10n_do_get_ncf(self):
        if not self:
            return super()._l10n_do_get_ncf()
        self.ensure_one()
        if self.timbro_pos_fiscal_origin_id:
            return self.timbro_pos_fiscal_origin_id.timbro_fiscal_number or ""
        if self._timbro_is_pos_session_aggregate():
            return ""
        return super()._l10n_do_get_ncf()

    def _timbro_invoice_lines(self):
        """Exclude Checkout voluntary tips before the fiscal mapper sees them."""
        return super()._timbro_invoice_lines().filtered(lambda line: not line.timbro_checkout_tip)

    def _timbro_snapshot(self):
        snapshot = super()._timbro_snapshot()
        for move in self:
            if move != self or not snapshot.get("lines"):
                continue
            tip_lines = move.invoice_line_ids.filtered(lambda line: line.timbro_checkout_tip)
            if tip_lines:
                for line in tip_lines:
                    computed = move._timbro_tax_totals(line)
                    snapshot["amount_untaxed"] = move.currency_id.round(
                        snapshot["amount_untaxed"] - computed["total_excluded"]
                    )
                    snapshot["amount_tax"] = move.currency_id.round(
                        snapshot["amount_tax"] - computed["total_included"] + computed["total_excluded"]
                    )
                    snapshot["amount_total"] = move.currency_id.round(
                        snapshot["amount_total"] - computed["total_included"]
                    )
            checkout_allocations = move.pos_order_ids.mapped("checkout_attempt_id.allocation_ids")
            if checkout_allocations:
                payment_entries = [
                    {
                        "method": dgii_payment_method_for_summary(allocation.payment_method_summary),
                        "amount": allocation.amount,
                    }
                    for allocation in checkout_allocations
                ]
            else:
                payments = move.pos_order_ids.mapped("payment_ids").filtered("amount")
                payment_entries = [
                    {
                        "method": payment.payment_method_id.timbro_dgii_payment_form,
                        "amount": payment.amount,
                    }
                    for payment in payments
                ]
                rounding = move._timbro_cash_rounding()
                cash_rounding = move.currency_id.round(rounding["untaxed"] + rounding["tax"])
                cash_methods = set(
                    payments.filtered(lambda payment: payment.payment_method_id.type == "cash").mapped(
                        "payment_method_id.timbro_dgii_payment_form"
                    )
                )
                if cash_rounding and len(cash_methods) == 1:
                    payment_entries.append({"method": cash_methods.pop(), "amount": -cash_rounding})
            try:
                fiscal_allocations = reconciled_fiscal_payment_allocations(
                    payment_entries,
                    snapshot["amount_total"],
                )
            except PaymentProjectionError as error:
                raise UserError(
                    self.env._(
                        "Los pagos de la orden no se pueden representar en la tabla fiscal: %(error)s",
                        error=str(error),
                    )
                ) from error
            if fiscal_allocations:
                snapshot["payment_allocations"] = fiscal_allocations
            fiscal = move.timbro_checkout_fiscal_recipient or {}
            buyer = fiscal.get("buyer") or {}
            if buyer.get("identityKind") == "domestic":
                snapshot["buyer"] = {
                    "legal_name": buyer.get("legalName"),
                    "tax_id": buyer.get("taxId"),
                    "email": buyer.get("email"),
                    "address": buyer.get("address"),
                }
            elif buyer.get("identityKind") == "foreign":
                snapshot["buyer"] = {
                    "identity_kind": "foreign",
                    "foreign_identifier": buyer.get("foreignId"),
                    "legal_name": buyer.get("legalName"),
                }
        return snapshot
