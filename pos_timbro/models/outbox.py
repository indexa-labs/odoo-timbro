# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.addons.l10n_do_timbro.mapping import request_source_coordinate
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
        string="POS order",
        required=False,
        index=True,
        ondelete="restrict",
        check_company=True,
    )

    _exactly_one_origin = models.Constraint(
        "CHECK ((move_id IS NOT NULL AND pos_order_id IS NULL) OR (move_id IS NULL AND pos_order_id IS NOT NULL))",
        "Each fiscal submission must belong to an invoice or to a POS order, but not both.",
    )

    @api.model
    def _create_from_pos_order(self, order, request):
        order.ensure_one()
        order.check_access("write")
        if not order.try_lock_for_update(allow_referencing=True):
            raise UserError(self.env._("The POS sale is being processed. Try again in a few seconds."))
        order.invalidate_recordset()
        if (
            order.company_id != order.session_id.company_id
            or order.company_id != order.config_id.company_id
            or order.session_id.config_id != order.config_id
        ):
            raise UserError(self.env._("The sale, session, and POS configuration must belong to the same company."))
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
                or order.l10n_do_document_code != "34"
                or not original_source
                or not order._timbro_direct_refund_snapshot()
                or request.get("type") != "E34"
                or request.get("modificationCode") != "3"
                or request.get("originalInvoiceId") != original_source.timbro_invoice_id
                or request.get("invoiceReference") != expected_source_id
                or not isinstance(request_source, dict)
                or request_source.get("id") != expected_source_id
                or str(request_source.get("version")) != expected_source_version
                or order.payment_ids.filtered(lambda payment: payment.payment_method_id.type == "pay_later")
            ):
                raise UserError(self.env._("Only a POS E34 return linked to an accepted E32 sale can create a source."))
        elif (
            order.state not in {"paid", "done"}
            or order.is_singly_invoiced
            or order.to_invoice
            or order.l10n_do_document_code != "32"
            or order.payment_ids.filtered(lambda payment: payment.payment_method_id.type == "pay_later")
        ):
            raise UserError(self.env._("Only a paid E32 sale without an invoice can be a direct Timbro source."))
        source_id, source_version = request_source_coordinate(request)
        if source_id != order._timbro_pos_source_identity() or source_version != str(
            order.timbro_source_version or "v1"
        ):
            raise UserError(self.env._("The fiscal reference does not belong to this POS order."))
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
