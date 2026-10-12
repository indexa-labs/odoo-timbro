# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.exceptions import UserError


class AccountMoveSend(models.AbstractModel):
    _inherit = "account.move.send"

    @api.model
    def _timbro_fiscal_origin(self, move):
        return move if move.timbro_source_id else move.browse()

    @api.model
    def _timbro_delivery_artifact(self, move, kind):
        origin = self._timbro_fiscal_origin(move)
        if not origin:
            return self.env["ir.attachment"]
        if kind == "pdf":
            digest = origin.timbro_pdf_sha256
            status = origin.timbro_pdf_status
        else:
            digest = origin.timbro_xml_sha256
            status = origin.timbro_xml_status
        if status != "ready" or not digest or not origin.timbro_invoice_id:
            return self.env["ir.attachment"]
        return self.env["ir.attachment"].search(
            [
                ("res_model", "=", origin._name),
                ("res_id", "=", origin.id),
                ("company_id", "=", origin.company_id.id),
                ("timbro_invoice_id", "=", origin.timbro_invoice_id),
                ("timbro_invoice_id", "=", origin.timbro_invoice_id),
                ("timbro_file_kind", "=", kind),
                ("timbro_file_sha256", "=", digest),
            ],
            limit=1,
        )

    @api.model
    def _timbro_sends(self, move):
        """Whether Timbro, not Odoo, emails this move's e-CF to the customer."""
        return bool(self._timbro_fiscal_origin(move)) and move.company_id.timbro_ecf_sender == "timbro"

    @api.model
    def _timbro_fiscal_delivery_blocker(self, move):
        origin = self._timbro_fiscal_origin(move)
        if not origin:
            return False
        if origin.timbro_invoice_status not in {"accepted", "accepted_with_findings"}:
            return self.env._("Timbro has not confirmed this e-CF. Check its status before sending the invoice.")
        if self._timbro_sends(move):
            # Timbro holds the signed files and attaches them itself.
            return False
        if not self._timbro_delivery_artifact(move, "pdf"):
            return self.env._("Timbro accepted this e-CF, but its fiscal PDF is not archived yet.")
        if not self._timbro_delivery_artifact(move, "xml"):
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
    def _is_applicable_to_company(self, method, company):
        if method == "timbro":
            return company.timbro_ecf_sender == "timbro" and company.timbro_connection_state == "connected"
        return super()._is_applicable_to_company(method, company)

    @api.model
    def _get_default_sending_methods(self, move):
        methods = super()._get_default_sending_methods(move)
        if self._timbro_sends(move):
            return ["timbro" if method == "email" else method for method in methods]
        return methods

    @api.model
    def _is_applicable_to_move(self, method, move, **move_data):
        if method == "timbro":
            return self._timbro_sends(move) and bool(move.partner_id.email)
        return super()._is_applicable_to_move(method, move, **move_data)

    @api.model
    def _hook_if_success(self, moves_data, from_cron=False):
        result = super()._hook_if_success(moves_data, from_cron=from_cron)
        for move, move_data in moves_data.items():
            if "timbro" in move_data["sending_methods"] and self._is_applicable_to_move("timbro", move, **move_data):
                self._timbro_fiscal_origin(move)._timbro_deliver(move.partner_id.email)
        return result

    @api.model
    def _check_sending_data(self, moves, **custom_settings):
        if "email" in custom_settings.get("sending_methods", []):
            if emailed := moves.filtered(self._timbro_sends):
                raise UserError(
                    self.env._(
                        "Timbro emails the e-CF of %(invoices)s to the customer. Choose “by Timbro” instead of email.",
                        invoices=", ".join(emailed.mapped("display_name")),
                    )
                )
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
        if origin.timbro_invoice_status not in {"accepted", "accepted_with_findings"}:
            return attachments
        attachments |= self._timbro_delivery_artifact(move, "pdf")
        attachments |= self._timbro_delivery_artifact(move, "xml")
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
            if origin and origin.timbro_invoice_status in {"accepted", "accepted_with_findings"}:
                artifact = self._timbro_delivery_artifact(move, "pdf")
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

    def _is_ready_to_be_sent(self):
        """A fiscal document can be sent once Timbro accepted it and both of its files are archived here."""
        ready = super()._is_ready_to_be_sent()
        sender = self.env["account.move.send"]
        if not ready or not sender._timbro_fiscal_origin(self):
            return ready
        return not sender._timbro_fiscal_delivery_blocker(self) and all(
            sender._timbro_delivery_artifact(self, kind) for kind in ("pdf", "xml")
        )

    def _get_invoice_legal_documents(self, filetype, allow_fallback=False):
        self.ensure_one()
        sender = self.env["account.move.send"]
        if filetype != "pdf" or not sender._timbro_fiscal_origin(self):
            return super()._get_invoice_legal_documents(filetype, allow_fallback=allow_fallback)

        if blocker := sender._timbro_fiscal_delivery_blocker(self):
            raise UserError(blocker)
        pdf = sender._timbro_delivery_artifact(self, "pdf")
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
