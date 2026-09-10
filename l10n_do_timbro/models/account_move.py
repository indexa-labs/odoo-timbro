# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .mapping import MappingError, build_issue_request


class AccountMove(models.Model):
    _inherit = "account.move"

    _timbro_projected_fields = frozenset({
        "timbro_source_record_id",
        "timbro_source_revision",
        "timbro_operation_id",
        "timbro_operation_status",
        "timbro_fiscal_number",
        "timbro_signed_document_status",
        "timbro_signed_document_sha256",
        "timbro_printed_representation_status",
        "timbro_printed_representation_sha256",
        "timbro_printed_representation_profile",
        "timbro_printed_representation_profile_version",
        "timbro_printed_representation_result_code",
        "timbro_printed_representation_size",
        "timbro_printed_representation_page_count",
        "timbro_last_error_code",
        "timbro_last_error_message",
        "timbro_last_attempt_at",
    })

    timbro_source_record_id = fields.Char(string="Timbro source record", readonly=True, copy=False, index=True)
    timbro_source_revision = fields.Integer(string="Timbro source revision", readonly=True, copy=False, default=1)
    timbro_operation_id = fields.Char(string="Timbro operation", readonly=True, copy=False, index=True)
    timbro_operation_status = fields.Selection(
        [
            ("not_queued", "Not queued"),
            ("queued", "Queued"),
            ("processing", "Processing"),
            ("accepted", "Accepted"),
            ("accepted_with_findings", "Accepted with findings"),
            ("rejected", "Rejected"),
            ("authority_rejected", "Rejected by DGII"),
            ("outcome_unknown", "Outcome unknown"),
            ("intervention_required", "Intervention required"),
            ("blocked", "Blocked"),
        ],
        default="not_queued",
        readonly=True,
        copy=False,
        tracking=True,
    )
    timbro_fiscal_number = fields.Char(string="eNCF", readonly=True, copy=False, index=True)
    timbro_external_fiscal_number = fields.Char(
        string="External e-NCF (advanced)",
        copy=False,
        help="Explicit approved number used only when the company selects external numbering.",
    )
    timbro_external_numbering = fields.Boolean(compute="_compute_timbro_external_numbering")

    _timbro_external_fiscal_number_format = models.Constraint(
        "CHECK(timbro_external_fiscal_number IS NULL OR timbro_external_fiscal_number ~ '^E32[0-9]{10}$')",
        "The external E32 fiscal number must match E32 followed by ten digits.",
    )
    _timbro_external_fiscal_number_company_unique = models.Constraint(
        "UNIQUE(company_id, timbro_external_fiscal_number)",
        "An external E32 fiscal number can only be assigned once per company.",
    )
    _timbro_fiscal_number_company_unique = models.Constraint(
        "UNIQUE(company_id, timbro_fiscal_number)",
        "A Timbro fiscal number can only belong to one invoice per company.",
    )
    _timbro_operation_company_unique = models.Constraint(
        "UNIQUE(company_id, timbro_operation_id)",
        "A Timbro fiscal operation can only belong to one invoice per company.",
    )

    @api.depends("company_id.timbro_numbering_mode")
    def _compute_timbro_external_numbering(self):
        for move in self:
            move.timbro_external_numbering = move.company_id.timbro_numbering_mode == "external"
    timbro_signed_document_status = fields.Selection(
        [
            ("not_ready", "Not ready"),
            ("not_applicable", "Not applicable"),
            ("pending", "Pending"),
            ("ready", "Ready"),
            ("unavailable", "Unavailable"),
        ],
        default="not_ready",
        readonly=True,
        copy=False,
    )
    timbro_signed_document_sha256 = fields.Char(readonly=True, copy=False)
    timbro_printed_representation_status = fields.Selection(
        [
            ("not_ready", "Not ready"),
            ("not_applicable", "Not applicable"),
            ("pending", "Pending"),
            ("ready", "Ready"),
            ("unavailable", "Unavailable"),
        ],
        default="not_ready",
        readonly=True,
        copy=False,
    )
    timbro_printed_representation_sha256 = fields.Char(readonly=True, copy=False)
    timbro_printed_representation_profile = fields.Char(readonly=True, copy=False)
    timbro_printed_representation_profile_version = fields.Char(readonly=True, copy=False)
    timbro_printed_representation_result_code = fields.Char(readonly=True, copy=False)
    timbro_printed_representation_size = fields.Integer(readonly=True, copy=False)
    timbro_printed_representation_page_count = fields.Integer(readonly=True, copy=False)
    timbro_last_error_code = fields.Char(readonly=True, copy=False)
    timbro_last_error_message = fields.Text(readonly=True, copy=False)
    timbro_last_attempt_at = fields.Datetime(readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        if any(self._timbro_projected_fields.intersection(vals) for vals in vals_list):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_projection"):
                raise AccessError(_("Timbro fiscal projection fields are maintained by the connector."))
        return super().create(vals_list)

    def write(self, vals):
        if self._timbro_projected_fields.intersection(vals):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_projection"):
                raise AccessError(_("Timbro fiscal projection fields are maintained by the connector."))
        if "timbro_external_fiscal_number" in vals:
            number = vals["timbro_external_fiscal_number"]
            if number and not re.fullmatch(r"E32[0-9]{10}", number):
                raise ValidationError(_("The external E32 fiscal number must match E32 followed by ten digits."))
            changed = self.filtered(
                lambda move: move.state == "posted"
                and move.timbro_external_fiscal_number != vals["timbro_external_fiscal_number"]
            )
            if changed:
                raise UserError(_("The external e-NCF cannot change after an invoice is posted."))
        return super().write(vals)

    def _timbro_is_e32(self):
        self.ensure_one()
        return (
            self.move_type == "out_invoice"
            and self.l10n_latam_document_type_id
            and self.l10n_latam_document_type_id.code == "32"
        )

    def _timbro_snapshot(self):
        self.ensure_one()
        lines = []
        for line in self.invoice_line_ids.filtered(lambda candidate: candidate.display_type == "product"):
            treatments = line.tax_ids.mapped("timbro_tax_treatment")
            treatment = treatments[0] if len(treatments) == 1 else None
            lines.append(
                {
                    "source_line_id": line.id,
                    "description": line.name or line.product_id.display_name,
                    "item_kind": "service" if line.product_id.type == "service" else "good",
                    "measurement_unit": "unit",
                    "quantity": line.quantity,
                    "gross_unit_price": self._timbro_gross_unit_price(line),
                    "tax_treatment": treatment,
                }
            )
        return {
            "source_record_id": f"odoo.account.move:{self.company_id.id}:{self.id}",
            "source_revision": self.timbro_source_revision or 1,
            "currency": self.currency_id.name,
            "internal_invoice_number": f"INV/{self.id}",
            "internal_order_number": self.id,
            "payment_due": self.invoice_date_due if self.invoice_payment_term_id else None,
            "amount_untaxed": self.amount_untaxed,
            "amount_tax": self.amount_tax,
            "amount_total": self.amount_total,
            "external_fiscal_number": self.timbro_external_fiscal_number,
            "lines": lines,
        }

    def _timbro_gross_unit_price(self, line):
        """Use Odoo's tax engine so Source receives discounted gross pricing."""
        if line.quantity <= 0:
            raise MappingError("invalid_quantity", "Invoice line quantity must be positive", "Correct the line quantity and retry.")
        discounted_unit = line.price_unit * (1 - line.discount / 100)
        computed = line.tax_ids.compute_all(
            discounted_unit,
            currency=line.currency_id,
            quantity=line.quantity,
            product=line.product_id,
            partner=self.partner_id,
            is_refund=self.move_type in ("out_refund", "in_refund"),
        )
        return computed["total_included"] / line.quantity

    def _timbro_issue_request(self):
        self.ensure_one()
        return build_issue_request(self._timbro_snapshot(), numbering_mode=self.company_id.timbro_numbering_mode)

    def _timbro_enqueue_issue(self):
        Outbox = self.env["l10n_do_timbro.outbox"]
        for move in self.filtered(lambda record: record._timbro_is_e32() and record.state == "posted"):
            try:
                request = move._timbro_issue_request()
            except MappingError as error:
                raise UserError(_("Timbro mapping %(code)s: %(message)s. %(action)s", code=error.code, message=str(error), action=error.action)) from error
            outbox = Outbox.sudo()._create_from_move(move, request)
            move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
                {
                    "timbro_source_record_id": request["source_record_id"],
                    "timbro_source_revision": request["source_revision"],
                    "timbro_operation_status": "queued",
                }
            )
            if outbox.move_id != move:
                raise UserError(_("Timbro outbox company isolation check failed."))

    def _post(self, soft=True):
        moves = super()._post(soft=soft)
        moves._timbro_enqueue_issue()
        return moves
