# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from decimal import Decimal

from odoo import api, models
from odoo.exceptions import ValidationError


class PosOrderLine(models.Model):
    _inherit = "pos.order.line"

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
                raise ValidationError(self.env._("A POS return must be linked to a paid fiscal sale line."))
            total_refunded = refunded.get(source_line.id, Decimal("0"))
            if source_line.product_uom_id.compare(float(total_refunded), abs(source_line.qty)) > 0:
                raise ValidationError(
                    self.env._("The returned quantity exceeds the quantity available on the fiscal sale.")
                )
            refund_lines = source_line.refund_orderline_ids.filtered(lambda line: line.order_id.state != "cancel")
            if any(
                line.qty >= 0
                or line.product_id != source_line.product_id
                or line.order_id.refunded_order_id != source_line.order_id
                for line in refund_lines
            ):
                raise ValidationError(self.env._("Each return line must keep its original product and sale."))

    @api.model_create_multi
    def create(self, vals_list):
        source_lines = self._timbro_lock_refund_sources(
            vals.get("refunded_orderline_id") for vals in vals_list if vals.get("refunded_orderline_id")
        )
        records = super().create(vals_list)
        self._timbro_validate_refund_sources(source_lines)
        return records

    def write(self, vals):
        refund_fields = {"qty", "refunded_orderline_id", "product_id"}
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
