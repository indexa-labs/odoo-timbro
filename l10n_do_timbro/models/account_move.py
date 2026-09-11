# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .mapping import MappingError, build_issue_request


class AccountMove(models.Model):
    _inherit = "account.move"

    _timbro_supported_document_codes = frozenset({"31", "32", "33", "34", "41", "43", "44", "45", "46", "47"})
    _timbro_adjustment_document_codes = frozenset({"33", "34"})
    _timbro_snapshot_fields = frozenset({
        "timbro_special_regime_basis_kind", "timbro_special_regime_authority_reference",
        "timbro_exporter_kind", "timbro_export_authority_reference", "timbro_payment_type",
        "timbro_external_fiscal_number", "timbro_external_sequence_expires_on",
    })

    _timbro_projected_fields = frozenset({
        "timbro_received_document_id",
        "timbro_source_id",
        "timbro_source_version",
        "timbro_operation_id",
        "timbro_operation_status",
        "timbro_fiscal_number",
        "timbro_accepted_at",
        "timbro_signed_document_status",
        "timbro_signed_document_sha256",
        "timbro_signed_document_artifact_id",
        "timbro_printed_representation_status",
        "timbro_printed_representation_sha256",
        "timbro_printed_representation_artifact_id",
        "timbro_printed_representation_profile",
        "timbro_printed_representation_profile_version",
        "timbro_printed_representation_result_code",
        "timbro_printed_representation_size",
        "timbro_printed_representation_page_count",
        "timbro_artifact_archive_status",
        "timbro_last_error_code",
        "timbro_last_error_message",
        "timbro_last_attempt_at",
    })

    timbro_received_document_id = fields.Many2one(
        "l10n_do_timbro.received_document",
        string="Comprobante recibido de Timbro",
        readonly=True,
        copy=False,
        check_company=True,
        index=True,
        ondelete="restrict",
    )
    _timbro_received_document_unique = models.Constraint(
        "unique(timbro_received_document_id)",
        "A received Timbro document can create only one vendor bill.",
    )

    timbro_source_id = fields.Char(string="ID de origen Timbro", readonly=True, copy=False, index=True)
    timbro_source_version = fields.Char(string="Versión de origen Timbro", readonly=True, copy=False, default="v1")
    timbro_operation_id = fields.Char(string="Operación Timbro", readonly=True, copy=False, index=True)
    timbro_operation_status = fields.Selection(
        [
            ("not_queued", "No enviado a cola"),
            ("queued", "En cola"),
            ("processing", "Procesando"),
            ("accepted", "Aceptado"),
            ("accepted_with_findings", "Aceptado con observaciones"),
            ("rejected", "Rechazado"),
            ("authority_rejected", "Rechazado por DGII"),
            ("outcome_unknown", "Resultado desconocido"),
            ("intervention_required", "Requiere intervención"),
            ("blocked", "Bloqueado"),
        ],
        default="not_queued",
        readonly=True,
        copy=False,
        tracking=True,
    )
    timbro_fiscal_number = fields.Char(string="e-NCF", readonly=True, copy=False, index=True)
    timbro_accepted_at = fields.Char(
        string="Fecha de aceptación en Timbro",
        readonly=True,
        copy=False,
        help="Instante RFC 3339 autoritativo en que Timbro aceptó el documento fiscal.",
    )
    timbro_external_fiscal_number = fields.Char(
        string="e-NCF externo",
        copy=False,
        help="Número aprobado explícito que se usa solo cuando la empresa selecciona numeración externa.",
    )
    timbro_external_sequence_expires_on = fields.Date(
        string="Vencimiento de secuencia externa",
        copy=False,
        help="Fecha de vencimiento de la secuencia externa cuando la familia de comprobante la exige.",
    )
    timbro_external_numbering = fields.Boolean(compute="_compute_timbro_external_numbering")
    timbro_adjustment_correction = fields.Selection(
        [("cancel", "Anular"), ("correct_text", "Corregir texto"), ("correct_amounts", "Corregir importes")],
        string="Corrección de ajuste Timbro",
        copy=False,
    )
    timbro_adjustment_reason = fields.Char(string="Motivo del ajuste Timbro", copy=False)
    timbro_government_entity_kind = fields.Selection(
        [("central_government", "Gobierno central"), ("decentralized_or_autonomous", "Descentralizada o autónoma"),
         ("social_security", "Seguridad social"), ("other_noncommercial_government", "Otra entidad gubernamental no comercial")],
        string="Entidad gubernamental",
        copy=False,
    )
    timbro_government_authority_reference = fields.Char(string="Referencia de autoridad gubernamental", copy=False)
    timbro_special_regime_basis_kind = fields.Selection(
        [("special_law", "Ley especial"), ("ratified_contract", "Contrato ratificado"), ("ratified_agreement", "Acuerdo ratificado")],
        string="Base legal E44", copy=False,
    )
    timbro_special_regime_authority_reference = fields.Char(string="Referencia de autoridad E44", copy=False)
    timbro_exporter_kind = fields.Selection(
        [("national_exporter", "Exportador nacional"), ("free_zone_business", "Empresa de zona franca")],
        string="Clasificación de exportador E46", copy=False,
    )
    timbro_export_authority_reference = fields.Char(string="Referencia de autoridad E46", copy=False)
    timbro_payment_type = fields.Selection(
        [("1", "Efectivo"), ("2", "Crédito"), ("3", "Gratuito")],
        string="Tipo de pago Timbro", copy=False,
    )
    timbro_withholding_authority_reference = fields.Char(
        string="Referencia legal de retención",
        copy=False,
        help="Referencia legal explícita para la retención de pagos al exterior E47.",
    )

    _timbro_external_fiscal_number_format = models.Constraint(
        "CHECK(timbro_external_fiscal_number IS NULL OR timbro_external_fiscal_number ~ '^E(31|32|33|34|41|43|44|45|46|47)[0-9]{10}$')",
        "The external e-NCF must match its document type followed by ten digits.",
    )
    _timbro_external_fiscal_number_company_unique = models.Constraint(
        "UNIQUE(company_id, timbro_external_fiscal_number)",
        "An external e-NCF can only be assigned once per company.",
    )
    _timbro_fiscal_number_company_unique = models.Constraint(
        "UNIQUE(company_id, timbro_fiscal_number)",
        "A Timbro fiscal number can only belong to one invoice per company.",
    )
    _timbro_operation_company_unique = models.Constraint(
        "UNIQUE(company_id, timbro_operation_id)",
        "A Timbro fiscal operation can only belong to one invoice per company.",
    )

    @api.constrains("timbro_external_fiscal_number", "timbro_external_sequence_expires_on", "l10n_latam_document_type_id")
    def _check_timbro_external_fiscal_number_document_type(self):
        for move in self:
            # External numbering is a company-mode concern. A draft may
            # retain hidden external values while an operator switches the
            # company back to central numbering; those values must not make
            # central posting fail or reach Source.
            if move.company_id.timbro_numbering_mode != "external":
                continue
            number = move.timbro_external_fiscal_number
            document_type = move._timbro_document_code()
            if number and document_type and not re.fullmatch(rf"E{document_type}[0-9]{{10}}", number):
                raise ValidationError(_("The external e-NCF prefix must match the selected document type."))
            expiry = move.timbro_external_sequence_expires_on
            if expiry and not number:
                raise ValidationError(_("An external sequence expiry requires an external e-NCF."))
            if expiry and document_type in {"32", "34", "43"}:
                raise ValidationError(_("E32, E34, and E43 external numbering do not accept a sequence expiry."))
            if (
                number
                and move.company_id.timbro_numbering_mode == "external"
                and document_type in {"31", "33", "41", "44", "45", "46", "47"}
                and not expiry
            ):
                raise ValidationError(_("External E31, E33, E41, E44, E45, E46, and E47 numbering requires a sequence expiry."))

    @api.depends("company_id.timbro_numbering_mode")
    def _compute_timbro_external_numbering(self):
        for move in self:
            move.timbro_external_numbering = move.company_id.timbro_numbering_mode == "external"
    timbro_signed_document_status = fields.Selection(
        [
            ("not_ready", "No listo"),
            ("not_applicable", "No aplica"),
            ("pending", "Pendiente"),
            ("ready", "Listo"),
            ("unavailable", "No disponible"),
        ],
        string="Estado del documento firmado Timbro",
        default="not_ready",
        readonly=True,
        copy=False,
    )
    timbro_signed_document_sha256 = fields.Char(string="SHA-256 del documento firmado Timbro", readonly=True, copy=False)
    timbro_signed_document_artifact_id = fields.Char(string="ID de artefacto del documento firmado Timbro", readonly=True, copy=False)
    timbro_printed_representation_status = fields.Selection(
        [
            ("not_ready", "No listo"),
            ("not_applicable", "No aplica"),
            ("pending", "Pendiente"),
            ("ready", "Listo"),
            ("unavailable", "No disponible"),
        ],
        string="Estado de la representación impresa Timbro",
        default="not_ready",
        readonly=True,
        copy=False,
    )
    timbro_printed_representation_sha256 = fields.Char(string="SHA-256 de la representación impresa Timbro", readonly=True, copy=False)
    timbro_printed_representation_artifact_id = fields.Char(string="ID de artefacto de la representación impresa Timbro", readonly=True, copy=False)
    timbro_printed_representation_profile = fields.Char(string="Perfil de representación impresa Timbro", readonly=True, copy=False)
    timbro_printed_representation_profile_version = fields.Char(string="Versión del perfil de representación impresa Timbro", readonly=True, copy=False)
    timbro_printed_representation_result_code = fields.Char(string="Código de resultado de representación impresa Timbro", readonly=True, copy=False)
    timbro_printed_representation_size = fields.Integer(string="Tamaño de representación impresa Timbro", readonly=True, copy=False)
    timbro_printed_representation_page_count = fields.Integer(string="Páginas de representación impresa Timbro", readonly=True, copy=False)
    timbro_artifact_archive_status = fields.Selection(
        [
            ("not_ready", "No listo"),
            ("pending", "Pendiente de archivo"),
            ("partial", "Archivado parcialmente"),
            ("ready", "Archivado"),
            ("action_required", "Requiere acción"),
        ],
        string="Estado de archivo de artefactos Timbro",
        default="not_ready",
        readonly=True,
        copy=False,
    )
    timbro_last_error_code = fields.Char(string="Código del último error Timbro", readonly=True, copy=False)
    timbro_last_error_message = fields.Text(string="Mensaje del último error Timbro", readonly=True, copy=False)
    timbro_last_attempt_at = fields.Datetime(string="Último intento Timbro", readonly=True, copy=False)
    timbro_artifact_attachment_count = fields.Integer(
        string="Artefactos fiscales Timbro",
        compute="_compute_timbro_artifact_attachment_count",
        compute_sudo=True,
    )

    @api.model_create_multi
    def create(self, vals_list):
        if any(self._timbro_projected_fields.intersection(vals) for vals in vals_list):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_projection"):
                raise AccessError(_("Timbro fiscal projection fields are maintained by the connector."))
        return super().create(vals_list)

    def write(self, vals):
        if self._timbro_projected_fields.intersection(vals):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_projection"):
                raise AccessError(_("Timbro fiscal projection fields are maintained by the connector."))
        if "timbro_external_fiscal_number" in vals:
            number = vals["timbro_external_fiscal_number"]
            if number and not re.fullmatch(r"E(?:31|32|33|34|44|45|46)[0-9]{10}", number):
                raise ValidationError(_("The external e-NCF must match its document type followed by ten digits."))
            changed = self.filtered(
                lambda move: move.state == "posted"
                and move.timbro_external_fiscal_number != vals["timbro_external_fiscal_number"]
            )
            if changed:
                raise UserError(_("The external e-NCF cannot change after an invoice is posted."))
        if "timbro_external_sequence_expires_on" in vals:
            changed = self.filtered(
                lambda move: move.state == "posted"
                and str(move.timbro_external_sequence_expires_on) != str(vals["timbro_external_sequence_expires_on"])
            )
            if changed:
                raise UserError(_("The external sequence expiry cannot change after an invoice is posted."))
        if self._timbro_snapshot_fields.intersection(vals):
            accepted = self.filtered(lambda move: move.timbro_operation_status in {"accepted", "accepted_with_findings"})
            if accepted:
                raise UserError(_("Accepted Timbro fiscal documents cannot change their fiscal source facts."))
        return super().write(vals)

    @api.depends("timbro_operation_id")
    def _compute_timbro_artifact_attachment_count(self):
        counts = {}
        if self:
            self.env.cr.execute(
                """SELECT res_id, count(*)
                     FROM ir_attachment
                    WHERE res_model = 'account.move'
                      AND res_id IN %s
                      AND company_id IN %s
                      AND timbro_artifact_id IS NOT NULL
                    GROUP BY res_id""",
                [tuple(self.ids) or (0,), tuple(self.mapped("company_id").ids) or (0,)],
            )
            counts = dict(self.env.cr.fetchall())
        for move in self:
            move.timbro_artifact_attachment_count = counts.get(move.id, 0)

    def action_timbro_artifacts(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": _("Timbro fiscal artifacts"),
            "res_model": "ir.attachment",
            "view_mode": "list,form",
            "domain": [
                ("res_model", "=", "account.move"),
                ("res_id", "=", self.id),
                ("company_id", "=", self.company_id.id),
                ("timbro_artifact_id", "!=", False),
            ],
            "context": {"default_res_model": "account.move", "default_res_id": self.id},
        }

    def _timbro_document_code(self):
        self.ensure_one()
        return self.l10n_latam_document_type_id.code if self.l10n_latam_document_type_id else None

    def _timbro_is_supported_document(self):
        self.ensure_one()
        if self.move_type in ("out_invoice", "out_refund"):
            return self._timbro_document_code() in self._timbro_supported_document_codes - {"41", "43", "47"}
        return self.move_type in ("in_invoice", "in_refund") and self._timbro_document_code() in {"41", "43", "47"}

    def _timbro_buyer_snapshot(self, partner):
        identity_kind = partner.timbro_fiscal_identity_kind or "automatic"
        if not partner.vat and identity_kind != "foreign":
            return {"identity_kind": "anonymous"}
        buyer = {
            "legal_name": partner.name,
            "tax_id": partner.vat,
        }
        if partner.email:
            buyer["email"] = partner.email
        if partner.contact_address or partner.street:
            buyer["address"] = partner.contact_address or partner.street
        is_foreign = identity_kind == "foreign" or (
            identity_kind == "automatic" and partner.country_id and partner.country_id.code != "DO"
        )
        if is_foreign and partner.vat:
            buyer = {
                "identity_kind": getattr(partner, "timbro_e44_buyer_kind", False) or "foreign",
                "foreign_identifier": partner.vat,
                "legal_name": partner.name,
            }
        return buyer

    def _timbro_source_identity(self):
        """Return the stored identity, namespaced for connection replacement."""
        self.ensure_one()
        if self.timbro_source_id:
            return self.timbro_source_id
        company = self.company_id
        connection = company.timbro_source_connection_id or "unbound"
        return f"odoo:{company.id}:{company.timbro_environment}:{connection}:account.move:{self.id}"

    def _timbro_purchase_snapshot(self):
        """Map Community account.move seams for E41, E43, and E47 workflows."""
        document_type = self._timbro_document_code()
        lines = []
        for line in self.invoice_line_ids.filtered(lambda candidate: candidate.display_type == "product"):
            taxes = line.tax_ids.filtered(lambda tax: tax.timbro_additional_tax == "none")
            treatments = taxes.mapped("timbro_tax_treatment")
            treatment = treatments[0] if len(treatments) == 1 else "exempt"
            computed = self._timbro_tax_totals(line, taxes)
            lines.append({
                "source_line_id": str(line.id),
                "description": line.name or line.product_id.display_name,
                "item_kind": "service" if line.product_id.type == "service" else "good",
                "measurement_unit": getattr(line, "timbro_measurement_unit", False) or "31",
                "quantity": line.quantity,
                "gross_unit_price": computed["total_included"] / line.quantity,
                "tax_treatment": treatment,
                "itbis_withheld": getattr(line, "timbro_itbis_withheld", 0.0),
                "income_tax_withheld": getattr(line, "timbro_income_tax_withheld", 0.0),
            })
        currency = self.currency_id.name
        exchange_rate = None
        if currency != "DOP":
            if self.company_currency_id.name != "DOP":
                raise MappingError("company_currency_unsupported", "Timbro Source requires a DOP company currency", "Configure the company currency as DOP before retrying.")
            exchange_rate = self.currency_id._get_conversion_rate(self.currency_id, self.company_currency_id, self.company_id, self.invoice_date or fields.Date.context_today(self))
        return {
            "source_id": self._timbro_source_identity(),
            "source_version": self.timbro_source_version or "v1",
            "document_type": document_type,
            "currency": currency,
            "exchange_rate": exchange_rate,
            "internal_invoice_number": self.name,
            "internal_order_number": self.id,
            "amount_untaxed": self.amount_untaxed,
            "amount_tax": self.amount_tax,
            "amount_total": self.amount_total,
            "lines": lines,
            "payment_type": self.timbro_payment_type,
            "supplier": {
                "identity_number": self.partner_id.vat,
                "legal_name": self.partner_id.name,
                "contact_name": self.partner_id.name,
                "email": self.partner_id.email,
                "address": self.partner_id.contact_address or self.partner_id.street,
                "municipality_code": getattr(self.partner_id, "timbro_municipality_code", False) or "010000",
                "province_code": getattr(self.partner_id, "timbro_province_code", False) or "010000",
                "internal_code": str(self.partner_id.id),
            },
            "foreign_payee": {"foreign_identifier": self.partner_id.vat, "legal_name": self.partner_id.name},
            "withholding_basis": {
                "basis_kind": "dominican_source_income",
                "authority_reference": self.timbro_withholding_authority_reference,
            },
        }

    def _timbro_affected_family_move(self, move):
        """Resolve a note chain to the original sales document family."""
        seen = set()
        while move and move.id not in seen and move._timbro_document_code() in self._timbro_adjustment_document_codes:
            seen.add(move.id)
            move = move.debit_origin_id or move.reversed_entry_id
        return move

    def _timbro_invoice_lines(self):
        """Return the commercial lines that belong to the fiscal snapshot.

        Optional integration modules can narrow this recordset for amounts that
        Odoo accounts for on the move but that are outside the e-CF content.
        """
        self.ensure_one()
        return self.invoice_line_ids.filtered(lambda candidate: candidate.display_type == "product")

    def _timbro_snapshot(self):
        self.ensure_one()
        document_type = self._timbro_document_code()
        if document_type not in self._timbro_supported_document_codes:
            raise MappingError("document_type_missing", "The move has no supported Dominican document type", "Select one of E31, E32, E33, E34, E41, E43, E44, E45, E46, or E47 and retry.")
        if document_type in {"41", "43", "47"}:
            return self._timbro_purchase_snapshot()
        buyer = self._timbro_buyer_snapshot(self.partner_id)
        if document_type == "44" and "identity_kind" not in buyer:
            buyer["identity_kind"] = "domestic"
        lines = []
        non_billable_net = 0
        non_billable_total = 0
        sign = -1 if self.move_type in ("out_refund", "in_refund") else 1
        for line in self._timbro_invoice_lines():
            additional_taxes = line.tax_ids.filtered(
                lambda tax: tax.timbro_additional_tax != "none" or tax.timbro_special_regime_additional_code
            )
            if any(tax.timbro_additional_tax == "legal_tip" for tax in additional_taxes) and document_type == "44":
                raise MappingError("special_regime_additional_tax_ambiguous", "A generic legal-tip tax is ambiguous on E44", "Classify the line with an explicit E44 additional-tax code and retry.")
            if document_type != "44" and any(tax.timbro_special_regime_additional_code for tax in additional_taxes):
                raise MappingError("additional_tax_unsupported", "E44 additional-tax codes cannot be used on this document type", "Remove the E44 additional-tax classification and retry.")
            legal_taxes = additional_taxes.filtered(lambda tax: tax.timbro_additional_tax == "legal_tip")
            if len(legal_taxes) > 1 or any(
                tax.timbro_additional_tax != "legal_tip" for tax in additional_taxes if not tax.timbro_special_regime_additional_code
            ):
                raise MappingError("additional_tax_unsupported", "The invoice line has an unsupported Timbro additional tax configuration", "Keep at most one legal-tip tax on a line and retry.")
            base_taxes = line.tax_ids - additional_taxes
            treatments = base_taxes.mapped("timbro_tax_treatment")
            treatment = treatments[0] if len(treatments) == 1 else None
            legal_tip = legal_taxes[:1]
            if legal_tip:
                if self.currency_id.name != "DOP":
                    raise MappingError("legal_tip_foreign_currency", "Legal tip is not supported for foreign-currency Odoo invoices", "Use DOP for legal-tip documents or remove the legal-tip tax and retry.")
                if len(base_taxes) != 1 or treatments[0] not in {"itbis_18", "itbis_16", "zero_rated", "exempt"}:
                    raise MappingError("legal_tip_base_unsupported", "The legal-tip tax requires exactly one supported billable base treatment", "Configure exactly one ITBIS 18%, ITBIS 16%, zero-rated, or exempt base tax and a separate 10% legal-tip tax, then retry.")
                legal_tax = legal_tip[0]
                if (
                    legal_tax.amount_type != "percent"
                    or legal_tax.amount != 10
                    or legal_tax.price_include
                    or legal_tax.include_base_amount
                    or legal_tax.type_tax_use != "sale"
                ):
                    raise MappingError("legal_tip_configuration_invalid", "The legal-tip tax must be a price-excluded 10% sales tax that does not alter the base", "Configure the legal-tip account tax as 10% price-excluded with no base inclusion; the separate base tax may be price-included or price-excluded; then retry.")
                # Keep the posted Odoo legal-tip amount authoritative and prove
                # that the classified tax is actually included in its line total.
                all_taxes = self._timbro_tax_totals(line)
                legal_result = next((tax for tax in all_taxes["taxes"] if tax["id"] == legal_tax.id), None)
                if legal_result is None or not line.currency_id.is_zero(
                    legal_result["amount"] - line.currency_id.round(legal_result["base"] * legal_tax.amount / 100)
                ):
                    raise MappingError("legal_tip_amount_mismatch", "The posted Odoo legal-tip tax amount cannot be reconciled to its configured 10% base", "Use a standard 10% legal-tip sales tax without base inclusion and retry.")
            if treatment == "non_billable":
                computed = self._timbro_tax_totals(line, base_taxes)
                if not line.currency_id.is_zero(computed["total_included"] - computed["total_excluded"]):
                    raise MappingError("non_billable_tax_mismatch", "A non-billable line cannot carry a tax amount", "Use a zero-rated tax configuration for the non-billable line and retry.")
                non_billable_net += sign * computed["total_excluded"]
                non_billable_total += sign * computed["total_included"]
            additional_codes = additional_taxes.filtered(lambda tax: tax.timbro_special_regime_additional_code).mapped("timbro_special_regime_additional_code")
            if len(additional_codes) > 2:
                raise MappingError("special_regime_additional_tax_invalid", "An E44 line can carry at most two additional-tax codes", "Keep one or two explicit E44 additional-tax codes on the line and retry.")
            measurement_unit = getattr(line, "timbro_measurement_unit", False) or "43"
            lines.append(
                {
                    "source_line_id": line.id,
                    "description": line.name or line.product_id.display_name,
                    "item_kind": "service" if line.product_id.type == "service" else "good",
                    "quantity": line.quantity,
                    "gross_unit_price": self._timbro_gross_unit_price(line, base_taxes),
                    "tax_treatment": treatment,
                    "additional_tax": "legal_tip" if legal_tip else None,
                    "additional_tax_codes": additional_codes,
                    "measurement_unit": measurement_unit,
                }
            )
        affected_move = self.debit_origin_id or self.reversed_entry_id
        affected_operation_id = None
        original_source_id = None
        original_source_version = None
        affected_document_type = None
        affected_government_entity_kind = None
        affected_government_authority_reference = None
        if document_type in self._timbro_adjustment_document_codes:
            if not affected_move or affected_move.timbro_operation_status not in {"accepted", "accepted_with_findings"}:
                raise MappingError("affected_operation_not_accepted", "The adjustment is not linked to an accepted Timbro operation", "Post and accept the original invoice before retrying this adjustment.")
            affected_operation_id = affected_move.timbro_operation_id
            family_move = self._timbro_affected_family_move(affected_move)
            original_source_id = family_move.timbro_source_id
            original_source_version = family_move.timbro_source_version
            affected_document_type = family_move._timbro_document_code() if family_move else None
            if affected_document_type not in {"31", "32", "44", "45", "46"}:
                raise MappingError("affected_document_family_unsupported", "The accepted operation is not an outgoing sales document that can be adjusted", "Link this note to an accepted E31, E32, E44, E45, or E46 operation and retry.")
            buyer = self._timbro_buyer_snapshot(family_move.partner_id)
            # E44 distinguishes a foreign diplomat on the original document.
            # E33/E34 use the common foreign-buyer shape while retaining the
            # accepted original operation as their authoritative reference.
            if buyer.get("identity_kind") == "foreign_diplomat":
                buyer["identity_kind"] = "foreign"
            if affected_document_type == "45":
                affected_government_entity_kind = family_move.timbro_government_entity_kind
                affected_government_authority_reference = family_move.timbro_government_authority_reference
        currency = self.currency_id.name
        exchange_rate = None
        if currency != "DOP":
            if self.company_currency_id.name != "DOP":
                raise MappingError("company_currency_unsupported", "Timbro Source requires a DOP company currency", "Configure the company currency as DOP before retrying.")
            exchange_rate = self.currency_id._get_conversion_rate(
                self.currency_id, self.company_currency_id, self.company_id, self.invoice_date or fields.Date.context_today(self)
            )
        snapshot = {
            "source_id": self._timbro_source_identity(),
            "source_version": self.timbro_source_version or "v1",
            "document_type": document_type,
            "currency": currency,
            "exchange_rate": exchange_rate,
            "buyer": buyer,
            "internal_invoice_number": self.name,
            "internal_order_number": self.id,
            "payment_due": self.invoice_date_due if self.invoice_payment_term_id else None,
            "amount_untaxed": self.amount_untaxed - non_billable_net,
            "amount_tax": self.amount_tax,
            "amount_total": self.amount_total - non_billable_total,
            "amount_non_billable": non_billable_total,
            "government_entity_kind": self.timbro_government_entity_kind,
            "government_authority_reference": self.timbro_government_authority_reference,
            "affected_operation_id": affected_operation_id,
            "original_source_id": original_source_id,
            "original_source_version": original_source_version,
            "affected_document_type": affected_document_type,
            "affected_government_entity_kind": affected_government_entity_kind,
            "affected_government_authority_reference": affected_government_authority_reference,
            "adjustment_correction": self.timbro_adjustment_correction,
            "adjustment_reason": self.timbro_adjustment_reason,
            "issued_on": self.invoice_date,
            "signed_at": fields.Datetime.now(),
            "income_type": self.company_id.timbro_default_income_type,
            "payment_type": self.timbro_payment_type or ("2" if self.invoice_payment_term_id else "1"),
            "withholding_basis": {
                "basis_kind": "dominican_source_income",
                "authority_reference": self.timbro_withholding_authority_reference,
            },
            "issuer": {
                "tax_id": self.company_id.vat,
                "legal_name": self.company_id.name,
                "commercial_name": self.company_id.timbro_commercial_name or self.company_id.name,
                "address": self.company_id.partner_id.contact_address or self.company_id.partner_id.street,
                "municipality_code": self.company_id.timbro_municipality_code,
                "province_code": self.company_id.timbro_province_code,
                "phone": self.company_id.phone or self.company_id.partner_id.phone,
                "email": self.company_id.email or self.company_id.partner_id.email,
                "website": self.company_id.website,
                "seller_code": self.company_id.timbro_seller_code,
                "sales_zone": self.company_id.timbro_sales_zone,
            },
            "export_eligibility": {
                "exporter_kind": self.timbro_exporter_kind,
                "authority_reference": self.timbro_export_authority_reference,
            },
            "lines": lines,
        }
        if self.timbro_special_regime_basis_kind:
            snapshot["special_regime_basis"] = {
                "basis_kind": self.timbro_special_regime_basis_kind,
                "authority_reference": self.timbro_special_regime_authority_reference,
            }
        if self.company_id.timbro_numbering_mode == "external":
            snapshot.update({
                "external_fiscal_number": self.timbro_external_fiscal_number,
                "sequence_expires_on": self.timbro_external_sequence_expires_on,
            })
        return snapshot

    def _timbro_gross_unit_price(self, line, taxes=None):
        """Use Odoo's tax engine so Source receives discounted gross pricing."""
        computed = self._timbro_tax_totals(line, taxes)
        return computed["total_included"] / line.quantity

    def _timbro_tax_totals(self, line, taxes=None):
        """Return Odoo's discounted tax calculation for one invoice line."""
        if line.quantity <= 0:
            raise MappingError("invalid_quantity", "Invoice line quantity must be positive", "Correct the line quantity and retry.")
        discounted_unit = line.price_unit * (1 - line.discount / 100)
        return (taxes if taxes is not None else line.tax_ids).compute_all(
            discounted_unit,
            currency=line.currency_id,
            quantity=line.quantity,
            product=line.product_id,
            partner=self.partner_id,
            is_refund=self.move_type in ("out_refund", "in_refund"),
        )

    def _timbro_issue_request(self):
        self.ensure_one()
        return build_issue_request(self._timbro_snapshot(), numbering_mode=self.company_id.timbro_numbering_mode)

    def _timbro_enqueue_issue(self):
        Outbox = self.env["l10n_do_timbro.outbox"]
        for move in self.filtered(lambda record: record._timbro_is_supported_document() and record.state == "posted"):
            try:
                request = move._timbro_issue_request()
            except MappingError as error:
                raise UserError(_("Timbro mapping %(code)s: %(message)s. %(action)s", code=error.code, message=str(error), action=error.action)) from error
            outbox = Outbox.sudo()._create_from_move(move, request)
            move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
                {
                    "timbro_source_id": request["id"],
                    "timbro_source_version": outbox.source_version,
                    "timbro_operation_status": "queued",
                }
            )
            if outbox.move_id != move:
                raise UserError(_("Timbro outbox company isolation check failed."))

    def _timbro_assert_posting_readiness(self):
        for move in self.filtered(lambda record: record._timbro_is_supported_document()):
            company = move.company_id
            if company.timbro_connection_state != "connected":
                raise UserError(_(
                    "Connect this Odoo company to Timbro before posting fiscal documents."
                ))
            if not company._timbro_source_credential():
                raise UserError(_(
                    "Configure the Timbro credential environment variable before posting fiscal documents."
                ))
            if company.timbro_fiscal_readiness_state != "ready":
                raise UserError(_(
                    "Timbro fiscal readiness is %(state)s; refresh readiness and complete the applicable %(mode)s requirements before posting.",
                    state=company.timbro_fiscal_readiness_state or "unknown",
                    mode=("external-numbering" if company.timbro_numbering_mode == "external" else "central-numbering"),
                ))

    def _post(self, soft=True):
        self._timbro_assert_posting_readiness()
        moves = super()._post(soft=soft)
        moves._timbro_enqueue_issue()
        return moves

    def action_timbro_retry(self):
        """Retry a rejected or blocked mapping without touching accepted fiscal documents."""
        for move in self:
            if move.timbro_fiscal_number or move.timbro_operation_status in {"accepted", "accepted_with_findings"}:
                raise UserError(_("Accepted Timbro fiscal documents cannot be reissued."))
            if move.timbro_operation_status == "outcome_unknown":
                raise UserError(_("This Timbro operation has an ambiguous outcome; reconcile it before retrying."))
        self._timbro_enqueue_issue()
        return True


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    timbro_received_document_line_id = fields.Many2one(
        "l10n_do_timbro.received_document_line",
        string="Línea de comprobante recibido de Timbro",
        readonly=True,
        copy=False,
        check_company=True,
        index=True,
        ondelete="restrict",
    )
    _timbro_received_document_line_unique = models.Constraint(
        "unique(timbro_received_document_line_id)",
        "A received Timbro line can belong to only one vendor bill line.",
    )

    timbro_measurement_unit = fields.Char(
        string="Unidad de medida Timbro",
        default="43",
        copy=False,
        help="Código explícito de unidad DGII usado por las operaciones E44 y E46.",
    )
    timbro_itbis_withheld = fields.Monetary(string="ITBIS retenido Timbro", currency_field="currency_id", copy=False)
    timbro_income_tax_withheld = fields.Monetary(string="Impuesto sobre la renta retenido Timbro", currency_field="currency_id", copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        if any("timbro_received_document_line_id" in values for values in vals_list):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_projection"):
                raise AccessError(_("Timbro received-line links are maintained by the connector."))
        return super().create(vals_list)

    def write(self, values):
        if "timbro_received_document_line_id" in values:
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_projection"):
                raise AccessError(_("Timbro received-line links are maintained by the connector."))
        return super().write(values)


class ResPartner(models.Model):
    _inherit = "res.partner"

    timbro_fiscal_identity_kind = fields.Selection(
        [
            ("automatic", "Según el país"),
            ("domestic", "Identidad dominicana"),
            ("foreign", "Identidad extranjera"),
        ],
        string="Identidad fiscal Timbro",
        default="automatic",
        required=True,
        copy=False,
        help=(
            "Permite conservar una identidad extranjera aunque Checkout no proporcione un país. "
            "Según el país mantiene el comportamiento habitual de Odoo."
        ),
    )
    timbro_e44_buyer_kind = fields.Selection(
        [("domestic", "Contribuyente dominicano"), ("foreign_diplomat", "Diplomático extranjero")],
        string="Identidad del comprador E44",
        copy=False,
        help="Identidad explícita del comprador del Tipo 44 para clientes extranjeros; las exportaciones ordinarias usan la identidad del cliente extranjero.",
    )
