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

    l10n_do_buyer_identity = fields.Selection(
        [
            ("automatic", "Automatic"),
            ("domestic", "Dominican"),
            ("foreign", "Foreign"),
            ("special_regime", "Dominican Taxpayer (Special Regimes, E44)"),
            ("foreign_diplomat", "Foreign Diplomat (Special Regimes, E44)"),
        ],
        string="Buyer Identity",
        default="automatic",
        required=True,
        copy=False,
        help=(
            "Automatic treats the tax ID as foreign when the contact's country is not the Dominican Republic. "
            "Choose Foreign for a customer abroad without a country. The special-regime identities also offer the "
            "Comprobante para Regímenes Especiales (E44): a Dominican taxpayer with an RNC or cédula, or a foreign "
            "diplomat with their identification."
        ),
    )

    def _timbro_is_foreign_buyer(self):
        self.ensure_one()
        partner = self.commercial_partner_id
        identity = partner.l10n_do_buyer_identity or "automatic"
        return identity in ("foreign", "foreign_diplomat") or (
            identity == "automatic" and bool(partner.country_id) and partner.country_id.code != "DO"
        )

    def _timbro_special_regime_buyer_kind(self):
        """Return the E44 buyer kind of this customer, "domestic" or "foreign_diplomat", or False."""
        self.ensure_one()
        identity = self.commercial_partner_id.l10n_do_buyer_identity
        return {"special_regime": "domestic", "foreign_diplomat": "foreign_diplomat"}.get(identity, False)
