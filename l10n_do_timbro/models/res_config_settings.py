# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    timbro_ecf_sender = fields.Selection(related="company_id.timbro_ecf_sender", readonly=False)
    timbro_invoicing_state = fields.Selection(related="company_id.timbro_invoicing_state")
    timbro_invoicing_heading = fields.Char(related="company_id.timbro_invoicing_heading")
    timbro_invoicing_help = fields.Text(related="company_id.timbro_invoicing_help")
    timbro_setup_checklist = fields.Html(
        related="company_id.timbro_integration_id.invoices_setup_checklist", sanitize=False
    )
    timbro_can_record_sequences = fields.Boolean(related="company_id.timbro_integration_id.can_record_sequences")

    def action_timbro_send_test_invoice(self):
        self.ensure_one()
        return self.company_id._timbro_integration().action_send_test_invoice()

    def action_timbro_record_sequence(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Record e-NCF sequence"),
            "res_model": "l10n_do_timbro.sequence.record",
            "views": [(False, "form")],
            "target": "new",
            "context": {"default_company_id": self.company_id.id},
        }

    def action_timbro_open_invoices(self):
        return self.env["ir.actions.act_window"]._for_xml_id("account.action_move_out_invoice_type")
