# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later


from odoo import api, fields, models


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

    l10n_do_buyer_identity = fields.Selection(
        [
            ("automatic", "Automatic"),
            ("domestic", "Dominican"),
            ("foreign", "Foreign"),
            ("special_regime", "Dominican Taxpayer (Comprobante para Regímenes Especiales, E44)"),
            ("foreign_diplomat", "Foreign Diplomat (Comprobante para Regímenes Especiales, E44)"),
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

    l10n_do_government_entity_kind = fields.Selection(
        [
            ("central_government", "Central government"),
            ("decentralized_or_autonomous", "Decentralized or autonomous"),
            ("social_security", "Social security"),
            ("other_noncommercial_government", "Other noncommercial government entity"),
        ],
        string="Government Entity",
        help="Kind of government buyer for the Comprobante Gubernamental (E45). Leave empty for any other customer.",
    )

    def _commercial_fields(self):
        return [*super()._commercial_fields(), "l10n_do_government_entity_kind"]

    @api.depends("commercial_partner_id.l10n_do_buyer_identity")
    def _compute_l10n_do_document_prefixes(self):
        return super()._compute_l10n_do_document_prefixes()

    @api.model
    def _l10n_do_buyer_fact_fields(self):
        return super()._l10n_do_buyer_fact_fields() | {"l10n_do_buyer_identity"}

    def _l10n_do_is_foreign_buyer(self):
        self.ensure_one()
        identity = self.commercial_partner_id.l10n_do_buyer_identity or "automatic"
        if identity == "automatic":
            return super()._l10n_do_is_foreign_buyer()
        return identity in ("foreign", "foreign_diplomat")

    def _l10n_do_government_eligibility(self):
        """Return the E45 entity kind and authority reference of this government buyer.

        As in Timbro Checkout, the authority reference is "DGII RNC" and the buyer's RNC.
        """
        self.ensure_one()
        rnc = self._l10n_do_valid_domestic_tax_id()
        return self.commercial_partner_id.l10n_do_government_entity_kind, rnc and f"DGII RNC {rnc}"

    def _l10n_do_eligible_documents(self):
        documents = super()._l10n_do_eligible_documents()
        if self._timbro_special_regime_buyer_kind():
            documents.append("special_regime")
        if self._l10n_do_is_foreign_buyer():
            # Export is offered, never proposed: a customer abroad who buys here, such as a tourist, gets a
            # consumer invoice unless their default fiscal document says Export.
            documents.append("export")
        return documents

    def _timbro_special_regime_buyer_kind(self):
        """Return the E44 buyer kind of this customer, "domestic" or "foreign_diplomat", or False."""
        self.ensure_one()
        identity = self.commercial_partner_id.l10n_do_buyer_identity
        return {"special_regime": "domestic", "foreign_diplomat": "foreign_diplomat"}.get(identity, False)
