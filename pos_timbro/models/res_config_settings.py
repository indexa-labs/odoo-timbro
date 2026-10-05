# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import UserError


class ResConfigSettings(models.TransientModel):
    _inherit = "res.config.settings"

    pos_timbro_payments_key = fields.Char(string="Clave de pagos", groups="base.group_system")
    pos_timbro_payments_mode = fields.Selection(
        [("test", "Pruebas"), ("live", "En vivo")],
        string="Clave de pagos conectada",
        compute="_compute_pos_timbro_payments_mode",
    )

    @api.depends("company_id")
    def _compute_pos_timbro_payments_mode(self):
        for settings in self:
            settings.pos_timbro_payments_mode = settings.company_id._timbro_payments_environment()

    def execute(self):
        if self.env.user.has_group("base.group_system"):
            self.pos_timbro_payments_key = False
        return super().execute()

    def action_pos_timbro_save_payments_key(self):
        self.ensure_one()
        key = self.pos_timbro_payments_key
        self.pos_timbro_payments_key = False
        try:
            with self.env.cr.savepoint():
                self.company_id._timbro_set_payments_key(key)
        except UserError as error:
            # Settings save the form before running a button, so raising would roll back the cleared key.
            return {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": self.env._("No pudimos guardar la clave de pagos"),
                    "message": str(error),
                    "type": "danger",
                    "sticky": True,
                    "next": {"type": "ir.actions.client", "tag": "soft_reload"},
                },
            }
        return {"type": "ir.actions.client", "tag": "soft_reload"}
