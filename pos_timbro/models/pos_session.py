# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models
from odoo.exceptions import AccessError


class PosSession(models.Model):
    _inherit = "pos.session"

    l10n_do_pos_fiscal_family = fields.Selection(
        selection_add=[("e", "E-series (e-CF)")],
        ondelete={"e": "set null"},
    )

    def _prepare_session_move_vals(self, orders):
        values = super()._prepare_session_move_vals(orders)
        if orders:
            if orders[0].is_refund_or_negative():
                values["pos_session_refunds_id"] = self.id
            else:
                values["pos_session_sales_id"] = self.id
            values["l10n_latam_document_type_id"] = False
        return values

    def _create_partial_reversal_move_from_session_closing(self, order):
        self.ensure_one()
        order.ensure_one()
        direct_e32 = (
            order.l10n_do_pos_fiscal_family == "e"
            and order.l10n_do_document_code == "32"
            and bool(order.timbro_source_id)
        )
        if not direct_e32:
            return super()._create_partial_reversal_move_from_session_closing(order)

        if not self.env.su:
            order.check_access("read")
            order.check_access("write")
            self.check_access("read")

        invoice = order.account_move
        if invoice and not self.env.su:
            invoice.check_access("read")

        source = order._timbro_pos_source_outbox()
        source_matches = bool(
            source
            and source.pos_order_id == order
            and source.company_id == order.company_id
            and source.source_id == order.timbro_source_id
            and source.source_version == order.timbro_source_version
            and source.timbro_invoice_id == order.timbro_invoice_id
            and not source.move_id
        )
        same_company = self.company_id == order.company_id and invoice and invoice.company_id == order.company_id
        allowed_company = self.env.su or order.company_id in self.env.companies
        if not (
            order.session_id == self
            and self.state == "closed"
            and order.state in {"paid", "done"}
            and order.is_singly_invoiced
            and invoice
            and invoice.state == "posted"
            and invoice.move_type == "out_invoice"
            and invoice.timbro_pos_fiscal_origin_id == order
            and invoice.pos_order_ids == order
            and same_company
            and allowed_company
            and source_matches
        ):
            raise AccessError(
                self.env._("Session reversal requires the posted late invoice and matching POS fiscal source")
            )

        if self.env.su:
            return super()._create_partial_reversal_move_from_session_closing(order)

        # The native helper creates the reversal with sudo already. Keep the same
        # native accounting path and elevate only its session-move lookup, whose
        # POS-user rule no longer sees the aggregate after account_move is rebound.
        return super(PosSession, self.sudo())._create_partial_reversal_move_from_session_closing(order)
