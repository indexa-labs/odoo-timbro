# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import fields, models


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    timbro_origin = fields.Char(related="company_id.timbro_origin", readonly=False)
    timbro_source_connection_id = fields.Char(related="company_id.timbro_source_connection_id", readonly=True)
    timbro_credential_parameter = fields.Char(related="company_id.timbro_credential_parameter", readonly=False)
    timbro_environment = fields.Selection(related="company_id.timbro_environment", readonly=False)
    timbro_connection_state = fields.Selection(related="company_id.timbro_connection_state", readonly=True)
    timbro_readiness_message = fields.Text(related="company_id.timbro_readiness_message", readonly=True)
    timbro_last_checked_at = fields.Datetime(related="company_id.timbro_last_checked_at", readonly=True)
    timbro_legal_issuer_id = fields.Char(related="company_id.timbro_legal_issuer_id", readonly=True)
    timbro_custody_readiness_state = fields.Selection(
        related="company_id.timbro_custody_readiness_state", readonly=True
    )
    timbro_fiscal_readiness_state = fields.Selection(
        related="company_id.timbro_fiscal_readiness_state", readonly=True
    )
    timbro_payment_readiness_state = fields.Selection(
        related="company_id.timbro_payment_readiness_state", readonly=True
    )
    timbro_numbering_mode = fields.Selection(related="company_id.timbro_numbering_mode", readonly=False)
    timbro_numbering_readiness_ids = fields.One2many(
        related="company_id.timbro_numbering_readiness_ids", readonly=True
    )
    timbro_commercial_name = fields.Char(related="company_id.timbro_commercial_name", readonly=False)
    timbro_municipality_code = fields.Char(related="company_id.timbro_municipality_code", readonly=False)
    timbro_province_code = fields.Char(related="company_id.timbro_province_code", readonly=False)
    timbro_seller_code = fields.Char(related="company_id.timbro_seller_code", readonly=False)
    timbro_sales_zone = fields.Char(related="company_id.timbro_sales_zone", readonly=False)
    timbro_default_income_type = fields.Selection(related="company_id.timbro_default_income_type", readonly=False)

    def action_timbro_connect(self):
        self.ensure_one()
        return self.company_id.action_timbro_connect()

    def action_timbro_connection_attempts(self):
        self.ensure_one()
        return self.company_id.action_timbro_connection_attempts()

    def action_timbro_refresh_readiness(self):
        self.ensure_one()
        return self.company_id.action_timbro_refresh_readiness()

    def action_timbro_manage_numbering(self):
        self.ensure_one()
        return self.company_id.action_timbro_manage_numbering()
