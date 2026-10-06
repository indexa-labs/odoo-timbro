# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import json
import re

from odoo import api, fields, models
from odoo.addons.l10n_do_timbro.mapping import (
    HELD_FOR_REVIEW_ERROR_CODES,
    MappingError,
    request_source_coordinate,
)
from odoo.exceptions import UserError, ValidationError

from .pos_config import CONSUMER_IDENTITY_THRESHOLD_DOP


class PosOrder(models.Model):
    _name = "pos.order"
    _inherit = ["pos.order", "l10n_do_timbro.document_mixin"]

    l10n_do_pos_fiscal_family = fields.Selection(
        selection_add=[("e", "E-series (e-CF)")],
        ondelete={"e": "set null"},
    )

    _timbro_additional_projected_fields = frozenset({"timbro_source_id", "timbro_source_version"})

    timbro_source_id = fields.Char(string="Referencia enviada a Timbro", readonly=True, copy=False, index=True)
    timbro_source_version = fields.Char(
        string="Versión enviada a Timbro",
        readonly=True,
        copy=False,
        default="v1",
    )

    l10n_do_document_code = fields.Selection(
        selection=[
            ("31", "Factura de Crédito Fiscal (E31)"),
            ("32", "Factura de Consumo (E32)"),
            ("34", "Nota de Crédito (E34)"),
            ("44", "Comprobante para Regímenes Especiales (E44)"),
            ("45", "Factura Gubernamental (E45)"),
            ("46", "Factura de Exportación (E46)"),
        ],
        string="Tipo de comprobante Timbro",
        copy=False,
        readonly=True,
    )
    l10n_do_government_entity_kind = fields.Selection(
        selection=[
            ("central_government", "Gobierno central"),
            ("decentralized_or_autonomous", "Descentralizada o autónoma"),
            ("social_security", "Seguridad social"),
            ("other_noncommercial_government", "Otra entidad gubernamental no comercial"),
        ],
        string="Entidad gubernamental Timbro",
        copy=False,
        readonly=True,
    )
    l10n_do_government_authority_reference = fields.Char(
        string="Referencia de autoridad gubernamental Timbro",
        copy=False,
        readonly=True,
    )
    l10n_do_special_regime_basis_kind = fields.Selection(
        selection=[
            ("special_law", "Ley especial"),
            ("ratified_contract", "Contrato ratificado"),
            ("ratified_agreement", "Acuerdo ratificado"),
        ],
        string="Base legal E44 Timbro",
        copy=False,
        readonly=True,
    )
    l10n_do_special_regime_authority_reference = fields.Char(
        string="Referencia de autoridad E44 Timbro",
        copy=False,
        readonly=True,
    )
    l10n_do_exporter_kind = fields.Selection(
        selection=[
            ("national_exporter", "Exportador nacional"),
            ("free_zone_business", "Empresa de zona franca"),
        ],
        string="Clasificación de exportador E46 Timbro",
        copy=False,
        readonly=True,
    )
    l10n_do_export_authority_reference = fields.Char(
        string="Referencia de autoridad E46 Timbro",
        copy=False,
        readonly=True,
    )
    timbro_fiscal_state = fields.Selection(
        selection=[
            ("commercial_paid", "Pagado comercialmente"),
            ("fiscal_pending", "Factura en proceso"),
            ("fiscal_issued", "Factura emitida"),
            ("fiscal_unknown", "Factura sin confirmar"),
            ("action_required", "Factura con problema"),
        ],
        string="Estado fiscal Timbro",
        compute="_compute_timbro_fiscal_state",
        store=True,
        readonly=True,
    )
    timbro_receipt_fiscal_number = fields.Char(
        string="e-NCF del comprobante",
        compute="_compute_timbro_receipt_fiscal_number",
        readonly=True,
        copy=False,
    )

    @api.depends(
        "state",
        "l10n_do_pos_fiscal_family",
        "account_move",
        "account_move.timbro_source_id",
        "account_move.timbro_source_version",
        "account_move.timbro_invoice_id",
        "account_move.timbro_invoice_status",
        "account_move.timbro_fiscal_number",
        "account_move.timbro_accepted_at",
        "account_move.timbro_xml_sha256",
        "timbro_source_version",
        "timbro_invoice_id",
        "timbro_invoice_status",
        "timbro_fiscal_number",
        "timbro_accepted_at",
        "timbro_source_id",
        "timbro_xml_sha256",
    )
    def _compute_timbro_fiscal_state(self):
        for order in self:
            if order.state not in ("paid", "done"):
                order.timbro_fiscal_state = False
            elif order.l10n_do_pos_fiscal_family != "e":
                order.timbro_fiscal_state = "commercial_paid"
            else:
                status = (
                    order.timbro_invoice_status if order.timbro_source_id else order.account_move.timbro_invoice_status
                )
                if status in {"accepted", "accepted_with_findings"}:
                    order.timbro_fiscal_state = (
                        "fiscal_issued" if order._timbro_has_accepted_fiscal_identity() else "fiscal_pending"
                    )
                elif status == "outcome_unknown":
                    order.timbro_fiscal_state = "fiscal_unknown"
                elif status in {"rejected", "authority_rejected", "intervention_required", "blocked"}:
                    order.timbro_fiscal_state = "action_required"
                else:
                    order.timbro_fiscal_state = "fiscal_pending"

    def _timbro_has_accepted_fiscal_identity(self):
        self.ensure_one()
        projection = self if self.timbro_source_id else self.account_move
        return bool(
            projection
            and projection.timbro_source_id
            and projection.timbro_source_version
            and projection.timbro_invoice_id
            and projection.timbro_fiscal_number
            and projection.timbro_accepted_at
            and projection.timbro_xml_sha256
        )

    def _l10n_do_pos_fiscal_route_is_unresolved(self):
        self.ensure_one()
        if self.l10n_do_pos_fiscal_family != "e" or self.state not in {"draft", "paid", "done", "invoiced"}:
            return super()._l10n_do_pos_fiscal_route_is_unresolved()

        projection = self if self.timbro_source_id else self.account_move
        accepted = bool(projection and projection.timbro_invoice_status in {"accepted", "accepted_with_findings"})
        return not (accepted and self._timbro_has_accepted_fiscal_identity())

    @api.depends(
        "timbro_fiscal_state",
        "timbro_source_id",
        "timbro_fiscal_number",
        "account_move",
        "account_move.timbro_fiscal_number",
    )
    def _compute_timbro_receipt_fiscal_number(self):
        for order in self:
            if order.timbro_fiscal_state != "fiscal_issued":
                order.timbro_receipt_fiscal_number = False
            elif order.timbro_source_id:
                order.timbro_receipt_fiscal_number = order.timbro_fiscal_number
            else:
                order.timbro_receipt_fiscal_number = order.account_move.timbro_fiscal_number

    def _timbro_pos_source_identity(self):
        self.ensure_one()
        if self.timbro_source_id:
            return self.timbro_source_id
        company = self.company_id
        return f"odoo:{company._timbro_current_database_uuid()}:{company.id}:pos.order:{self.uuid or self.id}"

    def _timbro_enqueue_pos_issue(self):
        Outbox = self.env["l10n_do_timbro.outbox"].sudo()
        for order in self:
            order.check_access("write")
            if not order.try_lock_for_update(allow_referencing=True):
                raise UserError(self.env._("La venta POS se está procesando. Inténtalo otra vez en unos segundos."))
            order.invalidate_recordset()
            if order.is_refund:
                order.refunded_order_id._timbro_direct_e32_source_outbox()
            held = None
            try:
                request = order._timbro_pos_issue_request()
            except MappingError as error:
                if error.code not in HELD_FOR_REVIEW_ERROR_CODES:
                    raise UserError(
                        self.env._("%(message)s. %(action)s", message=str(error), action=error.action)
                    ) from error
                held = error
                request = order._timbro_pos_issue_request(reconcile_totals=False)

            outbox = Outbox._create_from_pos_order(order, request)
            source_id, _source_version = request_source_coordinate(request)
            projection = {
                "timbro_source_id": source_id,
                "timbro_source_version": outbox.source_version,
            }
            if order.timbro_invoice_status in {False, "not_queued", "queued"}:
                projection["timbro_invoice_status"] = "queued"
            order.sudo().with_context(l10n_do_timbro_internal_projection=True).write(projection)
            if held:
                outbox._hold_for_review(held)

    def _timbro_requires_consumer_identity(self):
        self.ensure_one()
        dop = self.env.ref("base.DOP")
        total_dop = self.currency_id._convert(
            self.amount_total,
            dop,
            self.company_id,
            fields.Date.to_date(self.date_order) or fields.Date.today(),
        )
        return dop.compare_amounts(total_dop, CONSUMER_IDENTITY_THRESHOLD_DOP) >= 0

    def write(self, vals):
        fiscal_identity_fields = {
            "partner_id",
            "fiscal_position_id",
            "to_invoice",
            "l10n_do_document_code",
            "l10n_do_government_entity_kind",
            "l10n_do_government_authority_reference",
            "l10n_do_special_regime_basis_kind",
            "l10n_do_special_regime_authority_reference",
            "l10n_do_exporter_kind",
            "l10n_do_export_authority_reference",
        }
        requested = fiscal_identity_fields.intersection(vals)
        if requested:
            for order in self.filtered(lambda record: record.state != "draft"):
                current = order._convert_to_write({field: order[field] for field in requested})
                if any(current[field] != (vals[field] or False) for field in requested):
                    raise UserError(self.env._("Los datos fiscales de una orden POS pagada no se pueden modificar."))
        return super().write(vals)

    def _timbro_pos_source_outbox(self):
        self.ensure_one()
        return self.env["l10n_do_timbro.outbox"].sudo().search([("pos_order_id", "=", self.id)], limit=1)

    def _timbro_direct_e32_source_outbox(self):
        """Return the retained, accepted direct E32 source for this POS sale."""
        self.ensure_one()
        outbox = self._timbro_pos_source_outbox()
        if not outbox:
            if self.timbro_source_id:
                raise ValidationError(self.env._("La referencia fiscal POS no tiene un comprobante retenido."))
            return outbox
        namespace = self.company_id._timbro_source_namespace()
        try:
            request = json.loads(outbox.payload_json)
            if not isinstance(request, dict):
                raise TypeError("The retained Invoice request is not an object")
            source = request.get("source")
            invoice_items = request.get("items")
            payment_terms = request.get("paymentTerms")
        except (TypeError, ValueError, KeyError) as error:
            raise ValidationError(
                self.env._("El comprobante original POS no conserva su solicitud fiscal completa.")
            ) from error
        if (
            self.is_refund
            or self.l10n_do_pos_fiscal_family != "e"
            or self.l10n_do_document_code != "32"
            or self.state not in {"paid", "done"}
            or outbox.company_id != self.company_id
            or outbox.pos_order_id != self
            or outbox.move_id
            or outbox.source_id != self.timbro_source_id
            or outbox.source_version != self.timbro_source_version
            or request.get("invoiceReference") != outbox.source_id
            or not isinstance(source, dict)
            or source.get("id") != outbox.source_id
            or str(source.get("version")) != str(outbox.source_version)
            or request.get("type") != "E32"
            or request.get("currency") != "DOP"
            or request.get("foreignCurrency")
            or not isinstance(invoice_items, list)
            or not invoice_items
            or not isinstance(payment_terms, dict)
            or payment_terms.get("type") != "immediate"
            or any(getattr(outbox, field_name) != value for field_name, value in namespace.items())
        ):
            raise ValidationError(self.env._("La venta original no es una fuente E32 directa de esta empresa."))
        if (
            self.timbro_invoice_status not in {"accepted", "accepted_with_findings"}
            or not self._timbro_has_accepted_fiscal_identity()
            or outbox.timbro_invoice_id != self.timbro_invoice_id
            or not re.fullmatch(r"E32[0-9]{10}", self.timbro_fiscal_number or "")
        ):
            raise ValidationError(
                self.env._("La operación fiscal original E32 debe estar aceptada antes de la devolución.")
            )
        return outbox

    def action_pos_order_paid(self):
        direct_refunds_to_issue = self.browse()
        for order in self.filtered(lambda record: record.l10n_do_pos_fiscal_family == "e" and record.is_refund):
            if order._timbro_direct_refund_snapshot() is not None:
                direct_refunds_to_issue |= order
                if order.l10n_do_document_code != "34":
                    order.write({"l10n_do_document_code": "34"})
        self._timbro_validate_persisted_order()
        result = super().action_pos_order_paid()
        direct_sources = self.filtered(
            lambda order: (
                order.l10n_do_pos_fiscal_family == "e"
                and order.l10n_do_document_code == "32"
                and not order.to_invoice
                and not order.is_singly_invoiced
                and not order.is_refund
                and not order.payment_ids.filtered(lambda payment: payment.payment_method_id.type == "pay_later")
            )
        )
        direct_sources._timbro_enqueue_pos_issue()
        direct_refunds_to_issue._timbro_enqueue_pos_issue()
        return result

    def _l10n_do_pos_issue_fiscal_document(self):
        self.ensure_one()
        if self.l10n_do_pos_fiscal_family == "e":
            return True
        return super()._l10n_do_pos_issue_fiscal_document()

    def _generate_pos_order_invoice(self):
        defer_fiscal_pdf = any(order.l10n_do_pos_fiscal_family == "e" for order in self)
        return super(
            PosOrder,
            self.with_context(
                l10n_do_timbro_internal_projection=False,
                l10n_do_timbro_hold_unreconciled_totals=True,
                generate_pdf=(False if defer_fiscal_pdf else self.env.context.get("generate_pdf", True)),
            ),
        )._generate_pos_order_invoice()

    def _prepare_invoice_vals(self):
        vals = super()._prepare_invoice_vals()
        if len(self) == 1 and self.l10n_do_pos_fiscal_family == "e":
            if self.is_refund:
                original = self.refunded_order_id
                direct_original_source = original._timbro_direct_e32_source_outbox() if original else False
                if direct_original_source:
                    direct_snapshot = self._timbro_direct_refund_snapshot()
                    direct_refund_source = self._timbro_pos_source_outbox()
                    if direct_snapshot and (
                        not direct_refund_source
                        or direct_refund_source.source_id != self.timbro_source_id
                        or direct_refund_source.source_version != self.timbro_source_version
                    ):
                        raise ValidationError(
                            self.env._("La devolución necesita conservar su única fuente E34 antes del crédito.")
                        )
                    if direct_refund_source and not direct_snapshot:
                        raise ValidationError(
                            self.env._("La fuente fiscal de esta devolución no corresponde a sus líneas POS.")
                        )
                    vals.update(
                        {
                            "l10n_latam_document_type_id": False,
                            "reversed_entry_id": (
                                original.account_move.id
                                if original.account_move and original.is_singly_invoiced
                                else False
                            ),
                            "timbro_pos_fiscal_origin_id": self.id,
                        }
                    )
                    return vals
                if (
                    not original
                    or not original.account_move
                    or original.account_move.timbro_invoice_status not in {"accepted", "accepted_with_findings"}
                ):
                    raise ValidationError(
                        self.env._(
                            "La nota E34 solo puede prepararse desde una devolución POS enlazada "
                            "a una operación aceptada."
                        )
                    )
                fiscal_lines = self._timbro_refund_fiscal_lines()
                if fiscal_lines:
                    document_type = self.env["l10n_latam.document.type"]._timbro_for_code("34")
                    vals.update(
                        {
                            "l10n_latam_document_type_id": document_type.id,
                            "reversed_entry_id": original.account_move.id,
                            "l10n_do_adjustment_correction": self._timbro_refund_correction_kind(),
                            "l10n_do_adjustment_reason": self.pos_reference or self.name,
                        }
                    )
                else:
                    vals.update(
                        {
                            "l10n_latam_document_type_id": False,
                            "reversed_entry_id": original.account_move.id,
                        }
                    )
                return vals
            document_type = self.env["l10n_latam.document.type"]._timbro_for_code(self.l10n_do_document_code)
            vals["l10n_latam_document_type_id"] = document_type.id
            if self.l10n_do_document_code == "45":
                vals.update(
                    {
                        "l10n_do_government_entity_kind": self.l10n_do_government_entity_kind,
                        "l10n_do_government_authority_reference": self.l10n_do_government_authority_reference,
                    }
                )
            elif self.l10n_do_document_code == "44":
                vals.update(
                    {
                        "l10n_do_special_regime_basis_kind": self.l10n_do_special_regime_basis_kind,
                        "l10n_do_special_regime_authority_reference": self.l10n_do_special_regime_authority_reference,
                    }
                )
            elif self.l10n_do_document_code == "46":
                vals.update(
                    {
                        "l10n_do_exporter_kind": self.l10n_do_exporter_kind,
                        "l10n_do_export_authority_reference": self.l10n_do_export_authority_reference,
                    }
                )
        source_rows = (
            self.env["l10n_do_timbro.outbox"]
            .sudo()
            .search(
                [
                    ("pos_order_id", "in", self.ids),
                ]
            )
        )
        direct_source_order_ids = set(source_rows.mapped("pos_order_id").ids)
        direct_fiscal_sources = self.filtered(lambda order: order.id in direct_source_order_ids)
        if direct_fiscal_sources:
            if len(self) != 1 or len(direct_fiscal_sources) != 1:
                raise ValidationError(
                    self.env._("Una factura POS tardía solo puede conservar un origen fiscal directo.")
                )
            source_order = direct_fiscal_sources.ensure_one()
            if source_order.is_singly_invoiced:
                raise ValidationError(self.env._("Este pedido POS ya tiene una factura individual."))
            vals.update(
                {
                    "timbro_pos_fiscal_origin_id": source_order.id,
                    "l10n_latam_document_type_id": False,
                }
            )
        return vals
