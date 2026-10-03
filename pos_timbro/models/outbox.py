# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.addons.l10n_do_timbro.models.mapping import request_source_coordinate
from odoo.addons.l10n_do_timbro.models.outbox import TimbroOutbox as BaseTimbroOutbox
from odoo.exceptions import UserError


class TimbroPosOutbox(models.Model):
    _inherit = "l10n_do_timbro.outbox"

    # POS is optional: only the POS addon makes move_id nullable and adds the
    # second typed source relation on the shared fiscal outbox table.
    _admitted_source_fields = BaseTimbroOutbox._admitted_source_fields | frozenset({"pos_order_id"})

    move_id = fields.Many2one(required=False, ondelete="restrict")
    pos_order_id = fields.Many2one(
        "pos.order",
        string="Pedido POS",
        required=False,
        index=True,
        ondelete="restrict",
        check_company=True,
    )

    _exactly_one_origin = models.Constraint(
        "CHECK ((move_id IS NOT NULL AND pos_order_id IS NULL) OR (move_id IS NULL AND pos_order_id IS NOT NULL))",
        "Cada envío fiscal debe pertenecer a una factura o a un pedido POS, pero no a ambos.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        default_order_id = self.default_get(["pos_order_id"]).get("pos_order_id")
        if any(vals.get("pos_order_id", default_order_id) for vals in vals_list):
            self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro", "pos_timbro")
        return super().create(vals_list)

    @api.model
    def _create_from_pos_order(self, order, request):
        order.ensure_one()
        order.check_access("write")
        order.config_id._l10n_do_pos_check_fiscal_route_admission(order.l10n_do_pos_fiscal_family)
        if not order.try_lock_for_update(allow_referencing=True):
            raise UserError(self.env._("La venta POS se está procesando. Inténtalo otra vez en unos segundos."))
        order.invalidate_recordset()
        if (
            order.company_id != order.session_id.company_id
            or order.company_id != order.config_id.company_id
            or order.session_id.config_id != order.config_id
        ):
            raise UserError(
                self.env._("La venta, la sesión y la configuración POS deben pertenecer a la misma empresa.")
            )
        if order.l10n_do_pos_fiscal_family != "e":
            raise UserError(self.env._("Only an E-series POS sale can create a Timbro fiscal submission."))
        if order.is_refund:
            original = order.refunded_order_id
            original_source = original._timbro_direct_e32_source_outbox() if original else False
            request_source = request.get("source")
            expected_source_id = order._timbro_pos_source_identity()
            expected_source_version = str(order.timbro_source_version or "v1")
            if (
                order.state not in {"paid", "done"}
                or not order.to_invoice
                or order.timbro_document_code != "34"
                or not original_source
                or not order._timbro_direct_refund_snapshot()
                or request.get("type") != "E34"
                or request.get("modificationCode") != "3"
                or request.get("originalInvoiceId") != original_source.operation_id
                or request.get("invoiceReference") != expected_source_id
                or not isinstance(request_source, dict)
                or request_source.get("id") != expected_source_id
                or str(request_source.get("version")) != expected_source_version
                or order.payment_ids.filtered(lambda payment: payment.payment_method_id.type == "pay_later")
            ):
                raise UserError(
                    self.env._("Solo una devolución POS E34 ligada a una venta E32 aceptada puede crear una fuente.")
                )
        elif (
            order.state not in {"paid", "done"}
            or order.is_singly_invoiced
            or order.to_invoice
            or order.timbro_document_code != "32"
            or order.payment_ids.filtered(lambda payment: payment.payment_method_id.type == "pay_later")
        ):
            raise UserError(self.env._("Solo una venta E32 pagada y sin factura puede ser origen directo de Timbro."))
        source_id, source_version = request_source_coordinate(request)
        if source_id != order._timbro_pos_source_identity() or source_version != str(
            order.timbro_source_version or "v1"
        ):
            raise UserError(self.env._("La referencia fiscal no corresponde a este pedido POS."))
        return self._admit_request(
            request,
            {"company_id": order.company_id.id, "pos_order_id": order.id},
            order.company_id._timbro_source_namespace(),
        )

    def _origin_record(self):
        self.ensure_one()
        if self.pos_order_id:
            return self.pos_order_id
        return super()._origin_record()

    @api.model
    def _held_condition(self):
        move_condition = super()._held_condition()
        pos_condition = f"""({self._table}.operation_id IS NULL AND EXISTS (
            SELECT 1
              FROM pos_order pos_order
              JOIN res_company company ON company.id = pos_order.company_id
             WHERE pos_order.id = {self._table}.pos_order_id
               AND company.timbro_numbering_mode = 'central'
               AND NOT EXISTS (
                   SELECT 1 FROM l10n_do_timbro_numbering_readiness readiness
                    WHERE readiness.company_id = pos_order.company_id
                      AND readiness.document_type = pos_order.timbro_document_code
                      AND readiness.status = 'ready'
               )
        ))"""
        return f"({move_condition} OR {pos_condition})"
