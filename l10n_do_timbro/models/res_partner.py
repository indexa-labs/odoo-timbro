# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later


from odoo import fields, models


class ResPartner(models.Model):
    _inherit = "res.partner"

    l10n_do_municipality_code = fields.Char(
        string="Municipio (código DGII)",
        size=6,
        copy=False,
        help="Código de seis dígitos de la Tabla III de la DGII del proveedor, si está disponible.",
    )
    l10n_do_province_code = fields.Char(
        string="Provincia (código DGII)",
        size=6,
        copy=False,
        help="Código de seis dígitos de la Tabla III de la DGII del proveedor, si está disponible.",
    )

    l10n_do_fiscal_identity_kind = fields.Selection(
        [
            ("automatic", "Según el país"),
            ("domestic", "Identidad dominicana"),
            ("foreign", "Identidad extranjera"),
        ],
        string="Identidad fiscal",
        default="automatic",
        required=True,
        copy=False,
        help=(
            "Marca «Identidad extranjera» para un cliente del exterior aunque no tenga país. "
            "«Según el país» usa el país del contacto."
        ),
    )
    l10n_do_e44_buyer_kind = fields.Selection(
        [("domestic", "Contribuyente dominicano"), ("foreign_diplomat", "Diplomático extranjero")],
        string="Identidad del comprador E44",
        copy=False,
        help=(
            "Marca a este cliente como comprador del Comprobante para Regímenes Especiales (E44): "
            "un contribuyente dominicano con RNC o cédula, o un diplomático extranjero con su identificación."
        ),
    )

    def _timbro_is_foreign_buyer(self):
        self.ensure_one()
        partner = self.commercial_partner_id
        identity_kind = partner.l10n_do_fiscal_identity_kind or "automatic"
        return identity_kind == "foreign" or (
            identity_kind == "automatic" and bool(partner.country_id) and partner.country_id.code != "DO"
        )
