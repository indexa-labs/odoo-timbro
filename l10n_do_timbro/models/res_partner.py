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
        help="Six-digit code from DGII Table III. Optional; sent only on purchase e-CF (E41) issued for this supplier.",
    )
    l10n_do_province_code = fields.Char(
        string="Province Code (DGII)",
        size=6,
        copy=False,
        help="Six-digit code from DGII Table III. Optional; sent only on purchase e-CF (E41) issued for this supplier.",
    )

    l10n_do_fiscal_identity_kind = fields.Selection(
        [
            ("automatic", "By country"),
            ("domestic", "Dominican identity"),
            ("foreign", "Foreign identity"),
        ],
        string="Fiscal Identity",
        default="automatic",
        required=True,
        copy=False,
        help=(
            "Choose “Foreign identity” for a customer abroad even when the contact has no country. “By country” "
            "uses the contact's country."
        ),
    )
    l10n_do_e44_buyer_kind = fields.Selection(
        [("domestic", "Dominican taxpayer"), ("foreign_diplomat", "Foreign diplomat")],
        string="Buyer Identity (Special Regimes, E44)",
        copy=False,
        help=(
            "Marks this customer as a buyer of the Comprobante para Regímenes Especiales (E44): a Dominican "
            "taxpayer with an RNC or cédula, or a foreign diplomat with their identification."
        ),
    )

    def _timbro_is_foreign_buyer(self):
        self.ensure_one()
        partner = self.commercial_partner_id
        identity_kind = partner.l10n_do_fiscal_identity_kind or "automatic"
        return identity_kind == "foreign" or (
            identity_kind == "automatic" and bool(partner.country_id) and partner.country_id.code != "DO"
        )
