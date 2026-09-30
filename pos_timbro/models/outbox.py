# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import _, api, fields, models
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

    @api.model
    def _create_from_pos_order(self, order, request):
        order.ensure_one()
        order.check_access("write")
        if not order.try_lock_for_update(allow_referencing=True):
            raise UserError(_("La venta POS se está procesando. Inténtalo otra vez en unos segundos."))
        order.invalidate_recordset()
        if (
            order.company_id != order.session_id.company_id
            or order.company_id != order.config_id.company_id
            or order.session_id.config_id != order.config_id
        ):
            raise UserError(_("La venta, la sesión y la configuración POS deben pertenecer a la misma empresa."))
        if (
            order.state not in {"paid", "done"}
            or order.is_singly_invoiced
            or order.to_invoice
            or order.is_refund
            or order.timbro_document_code != "32"
            or order.payment_ids.filtered(lambda payment: payment.payment_method_id.type == "pay_later")
        ):
            raise UserError(_("Solo una venta E32 pagada y sin factura puede ser origen directo de Timbro."))
        if request.get("id") != order._timbro_pos_source_identity() or str(request.get("version")) != str(
            order.timbro_source_version or "v1"
        ):
            raise UserError(_("La referencia fiscal no corresponde a este pedido POS."))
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
