# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from decimal import Decimal

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError


class PosOrderLine(models.Model):
    _inherit = "pos.order.line"

    timbro_checkout_tip = fields.Boolean(string="Propina Checkout", readonly=True, copy=False)
    timbro_checkout_tip_attempt_id = fields.Many2one(
        "pos_timbro.checkout_attempt",
        string="Intento de propina Checkout",
        readonly=True,
        copy=False,
        ondelete="restrict",
        check_company=True,
    )

    @api.model
    def _timbro_lock_refund_sources(self, source_ids):
        source_lines = self.browse(sorted(set(source_ids))).exists()
        if not source_lines:
            return source_lines
        self.flush_model(["qty", "refunded_orderline_id", "order_id"])
        self.env.cr.execute(
            "SELECT id FROM pos_order_line WHERE id IN %s ORDER BY id FOR UPDATE",
            [tuple(source_lines.ids)],
        )
        source_lines.invalidate_recordset(["qty", "refunded_qty", "refund_orderline_ids", "order_id"])
        return source_lines

    @api.model
    def _timbro_validate_refund_sources(self, source_lines):
        source_lines = source_lines.filtered(
            lambda line: line.order_id.l10n_do_pos_fiscal_family == "e" and not line.order_id.is_refund
        )
        if not source_lines:
            return
        source_lines.invalidate_recordset(["qty", "refunded_qty", "refund_orderline_ids"])
        self.env.cr.execute(
            """SELECT refund.refunded_orderline_id, COALESCE(SUM(-refund.qty), 0)
                 FROM pos_order_line refund
                 JOIN pos_order refund_order ON refund_order.id = refund.order_id
                WHERE refund.refunded_orderline_id IN %s
                  AND refund_order.state != 'cancel'
                GROUP BY refund.refunded_orderline_id""",
            [tuple(source_lines.ids)],
        )
        refunded = {line_id: Decimal(str(quantity)) for line_id, quantity in self.env.cr.fetchall()}
        for source_line in source_lines:
            if source_line.qty <= 0 or source_line.order_id.state not in {"paid", "done", "invoiced"}:
                raise ValidationError(
                    self.env._("Una devolución POS debe enlazarse a una línea de venta fiscal pagada.")
                )
            total_refunded = refunded.get(source_line.id, Decimal("0"))
            if source_line.product_uom_id.compare(float(total_refunded), abs(source_line.qty)) > 0:
                raise ValidationError(
                    self.env._("La cantidad devuelta supera la cantidad disponible de la venta fiscal.")
                )
            refund_lines = source_line.refund_orderline_ids.filtered(lambda line: line.order_id.state != "cancel")
            if any(
                line.qty >= 0
                or line.product_id != source_line.product_id
                or line.order_id.refunded_order_id != source_line.order_id
                for line in refund_lines
            ):
                raise ValidationError(
                    self.env._("Cada línea de devolución debe conservar su producto y venta de origen.")
                )

    def _timbro_assert_source_lines_immutable(self):
        for order in self.mapped("order_id"):
            if (
                order.l10n_do_pos_fiscal_family == "e"
                and order.state in {"paid", "done"}
                and order._timbro_pos_source_outbox()
            ):
                raise UserError(
                    self.env._("Las líneas de una orden POS con comprobante retenido no se pueden modificar.")
                )

    @api.model_create_multi
    def create(self, vals_list):
        if not (self.env.su and self.env.context.get("timbro_checkout_internal")):
            default_order_id = self.default_get(["order_id"]).get("order_id")
            order_ids = {vals.get("order_id", default_order_id) for vals in vals_list} - {False, None}
            orders = self.env["pos.order"].browse(order_ids).exists()
            if any(order._timbro_checkout_active_attempt() for order in orders):
                raise UserError(
                    self.env._("Las líneas no se pueden modificar mientras Checkout tiene una autorización activa.")
                )
        source_lines = self._timbro_lock_refund_sources(
            vals.get("refunded_orderline_id") for vals in vals_list if vals.get("refunded_orderline_id")
        )
        for order in source_lines.mapped("order_id"):
            order.config_id._l10n_do_pos_check_fiscal_route_admission(order.l10n_do_pos_fiscal_family)
        records = super().create(vals_list)
        self._timbro_validate_refund_sources(source_lines)
        return records

    def write(self, vals):
        if not (self.env.su and self.env.context.get("timbro_checkout_internal")):
            if any(line.order_id._timbro_checkout_active_attempt() for line in self):
                raise UserError(
                    self.env._("Las líneas no se pueden modificar mientras Checkout tiene una autorización activa.")
                )
        refund_fields = {"qty", "refunded_orderline_id", "product_id"}
        if refund_fields.intersection(vals) or {"price_unit", "discount", "tax_ids"}.intersection(vals):
            self._timbro_assert_source_lines_immutable()
        source_ids = set(self.mapped("refunded_orderline_id").ids)
        if vals.get("refunded_orderline_id"):
            source_ids.add(vals["refunded_orderline_id"])
        if refund_fields.intersection(vals):
            source_lines = self._timbro_lock_refund_sources(source_ids)
        else:
            source_lines = self.browse()
        result = super().write(vals)
        if refund_fields.intersection(vals):
            self.flush_recordset(["qty", "refunded_orderline_id", "order_id"])
            self._timbro_validate_refund_sources(source_lines)
        return result

    def _prepare_refund_data(self, refund_order):
        values = super()._prepare_refund_data(refund_order)
        if self.timbro_checkout_tip:
            values.update(
                {
                    "timbro_checkout_tip": True,
                    "timbro_checkout_tip_attempt_id": self.timbro_checkout_tip_attempt_id.id,
                }
            )
        return values

    @api.ondelete(at_uninstall=False)
    def _unlink_if_checkout_or_retained_source(self):
        if any(line.order_id._timbro_checkout_active_attempt() for line in self):
            raise UserError(
                self.env._("Las líneas no se pueden eliminar mientras Checkout tiene una autorización activa.")
            )
        self._timbro_assert_source_lines_immutable()
