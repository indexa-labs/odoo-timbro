# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import os

from odoo import fields, models


class ResCompany(models.Model):
    _inherit = "res.company"

    timbro_origin = fields.Char(
        string="Timbro HTTPS origin",
        help="The exact HTTPS origin for the Timbro source fiscal operations API.",
    )
    timbro_source_connection_id = fields.Char(
        string="Timbro source connection ID",
        copy=False,
        help="Non-secret source connection identifier returned by the activation boundary.",
    )
    timbro_credential_parameter = fields.Char(
        string="Credential environment variable",
        copy=False,
        groups="base.group_system",
        help="Name of the sensitive deployment environment variable containing this company's source credential. The secret is never a model field.",
    )
    timbro_connection_state = fields.Selection(
        [
            ("not_configured", "Not configured"),
            ("pending", "Activation pending"),
            ("connected", "Connected"),
            ("blocked", "Blocked"),
        ],
        default="not_configured",
        readonly=True,
        copy=False,
        tracking=True,
    )
    timbro_readiness_message = fields.Text(readonly=True, copy=False)
    timbro_last_checked_at = fields.Datetime(readonly=True, copy=False)
    timbro_numbering_mode = fields.Selection(
        [("central", "Central Timbro numbering"), ("external", "External numbering (advanced)")],
        default="central",
        required=True,
        help="Central numbering is the supported first slice. External numbering requires a separately reviewed contract.",
    )
    timbro_commercial_name = fields.Char(string="Timbro commercial name", copy=False)
    timbro_municipality_code = fields.Char(string="Timbro municipality code", copy=False)
    timbro_province_code = fields.Char(string="Timbro province code", copy=False)
    timbro_seller_code = fields.Char(string="Timbro seller code", copy=False)
    timbro_sales_zone = fields.Char(string="Timbro sales zone", copy=False)
    timbro_default_income_type = fields.Selection(
        [(code, code) for code in ("01", "02", "03", "04", "05", "06")],
        string="Timbro default income type", default="01", required=True, copy=False,
    )

    def _timbro_source_credential(self):
        self.ensure_one()
        key = self.timbro_credential_parameter
        if not key:
            return None
        return os.environ.get(key)
