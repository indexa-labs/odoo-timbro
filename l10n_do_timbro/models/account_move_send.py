# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.exceptions import UserError


class AccountMoveSend(models.AbstractModel):
    _inherit = "account.move.send"

    @api.model
    def _timbro_fiscal_origin(self, move):
        if move.timbro_source_id:
            return move
        if "timbro_pos_fiscal_origin_id" in move._fields:
            return move.timbro_pos_fiscal_origin_id
        return move.browse()

    @api.model
    def _timbro_delivery_artifact(self, move, kind):
        origin = self._timbro_fiscal_origin(move)
        if not origin:
            return self.env["ir.attachment"]
        if kind == "printed_representation":
            artifact_id = origin.timbro_printed_representation_artifact_id
            digest = origin.timbro_printed_representation_sha256
            status = origin.timbro_printed_representation_status
        else:
            artifact_id = origin.timbro_signed_document_artifact_id
            digest = origin.timbro_signed_document_sha256
            status = origin.timbro_signed_document_status
        if status != "ready" or not artifact_id or not digest or not origin.timbro_operation_id:
            return self.env["ir.attachment"]
        return self.env["ir.attachment"].search(
            [
                ("res_model", "=", origin._name),
                ("res_id", "=", origin.id),
                ("company_id", "=", origin.company_id.id),
                ("timbro_operation_id", "=", origin.timbro_operation_id),
                ("timbro_artifact_id", "=", artifact_id),
                ("timbro_artifact_kind", "=", kind),
                ("timbro_artifact_sha256", "=", digest),
            ],
            limit=1,
        )

    @api.model
    def _timbro_fiscal_delivery_blocker(self, move):
        origin = self._timbro_fiscal_origin(move)
        if not origin:
            return False
        if origin.timbro_operation_status not in {"accepted", "accepted_with_findings"}:
            return self.env._("Timbro has not confirmed this e-CF. Check its status before sending the invoice.")
        if not self._timbro_delivery_artifact(move, "printed_representation"):
            return self.env._("Timbro accepted this e-CF, but its fiscal PDF is not archived yet.")
        if not self._timbro_delivery_artifact(move, "signed_complete_document"):
            return self.env._("Timbro accepted this e-CF, but its signed XML is not archived yet.")
        return False

    @api.model
    def _get_alerts(self, moves, moves_data):
        alerts = super()._get_alerts(moves, moves_data)
        for move in moves:
            if blocker := self._timbro_fiscal_delivery_blocker(move):
                alerts[f"timbro_fiscal_delivery_{move.id}"] = {"level": "danger", "message": blocker}
        return alerts

    @api.model
    def _check_sending_data(self, moves, **custom_settings):
        result = super()._check_sending_data(moves, **custom_settings)
        blockers = [
            f"{move.display_name}: {blocker}"
            for move in moves
            if (blocker := self._timbro_fiscal_delivery_blocker(move))
        ]
        if blockers:
            raise UserError("\n".join(blockers))
        return result

    @api.model
    def _get_invoice_extra_attachments(self, move):
        attachments = super()._get_invoice_extra_attachments(move)
        origin = self._timbro_fiscal_origin(move)
        if not origin:
            return attachments
        attachments -= move.invoice_pdf_report_id
        if origin.timbro_operation_status not in {"accepted", "accepted_with_findings"}:
            return attachments
        attachments |= self._timbro_delivery_artifact(move, "printed_representation")
        attachments |= self._timbro_delivery_artifact(move, "signed_complete_document")
        return attachments

    @api.model
    def _get_placeholder_mail_attachments_data(self, move, invoice_edi_format=None, extra_edis=None, pdf_report=None):
        if self._timbro_fiscal_origin(move):
            return []
        return super()._get_placeholder_mail_attachments_data(
            move,
            invoice_edi_format=invoice_edi_format,
            extra_edis=extra_edis,
            pdf_report=pdf_report,
        )

    @api.model
    def _prepare_invoice_pdf_report(self, invoices_data):
        regular_invoices_data = {}
        for move, move_data in invoices_data.items():
            origin = self._timbro_fiscal_origin(move)
            if origin and origin.timbro_operation_status in {"accepted", "accepted_with_findings"}:
                artifact = self._timbro_delivery_artifact(move, "printed_representation")
                if artifact:
                    move_data["pdf_attachment_values"] = {
                        "name": move._get_invoice_report_filename(report=move_data["pdf_report"]),
                        "raw": artifact.raw,
                        "mimetype": "application/pdf",
                        "res_model": move._name,
                        "res_id": move.id,
                        "res_field": "invoice_pdf_report_file",
                    }
                    continue
            regular_invoices_data[move] = move_data
        if regular_invoices_data:
            return super()._prepare_invoice_pdf_report(regular_invoices_data)
        return None


class AccountMove(models.Model):
    _inherit = "account.move"

    def _get_invoice_legal_documents(self, filetype, allow_fallback=False):
        self.ensure_one()
        sender = self.env["account.move.send"]
        if filetype != "pdf" or not sender._timbro_fiscal_origin(self):
            return super()._get_invoice_legal_documents(filetype, allow_fallback=allow_fallback)

        if blocker := sender._timbro_fiscal_delivery_blocker(self):
            raise UserError(blocker)
        pdf = sender._timbro_delivery_artifact(self, "printed_representation")
        return [
            {
                "filename": attachment.name,
                "filetype": attachment.mimetype,
                "content": attachment.raw,
            }
            for attachment in pdf
        ]

    def _get_invoice_legal_documents_all(self, allow_fallback=False):
        self.ensure_one()
        sender = self.env["account.move.send"]
        if not sender._timbro_fiscal_origin(self):
            return super()._get_invoice_legal_documents_all(allow_fallback=allow_fallback)
        if blocker := sender._timbro_fiscal_delivery_blocker(self):
            raise UserError(blocker)
        return [
            {
                "filename": attachment.name,
                "filetype": attachment.mimetype,
                "content": attachment.raw,
            }
            for attachment in sender._get_invoice_extra_attachments(self)
        ]
