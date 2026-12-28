# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later


from odoo import fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    invoice_sending_method = fields.Selection(selection_add=[("timbro", "by Timbro")])

    l10n_do_municipality_code = fields.Char(
        string="Municipality Code (DGII)",
        size=6,
        copy=False,
        help=(
            "Six-digit code from DGII Table III. Optional; sent only on the Comprobante de Compras (E41) issued for "
            "this supplier."
        ),
    )
    l10n_do_province_code = fields.Char(
        string="Province Code (DGII)",
        size=6,
        copy=False,
        help=(
            "Six-digit code from DGII Table III. Optional; sent only on the Comprobante de Compras (E41) issued for "
            "this supplier."
        ),
    )

    def _timbro_special_regime_buyer_kind(self):
        """Return the E44 buyer kind of this customer, "domestic" or "foreign_diplomat", or False."""
        self.ensure_one()
        identity = self.commercial_partner_id.l10n_do_buyer_identity
        return {"special_regime": "domestic", "foreign_diplomat": "foreign_diplomat"}.get(identity, False)
