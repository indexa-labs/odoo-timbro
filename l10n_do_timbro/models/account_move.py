# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import re
from decimal import Decimal

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .l10n_latam_document_type import DOCUMENT_TYPE_NAMES
from .mapping import (
    HELD_FOR_REVIEW_ERROR_CODES,
    SUPPORTED_DOCUMENT_TYPES,
    TOTALS_CHECKED_DOCUMENT_TYPES,
    MappingError,
    allocate_cumulatively,
    build_issue_request,
    check_fiscal_totals,
    check_unit_price_precision,
    discounted_unit_price,
    exact_unit_price,
    net_unit_price_from_total,
    request_source_coordinate,
)

_FISCAL_NUMBER_TYPE_PATTERN = "E(" + "|".join(sorted(SUPPORTED_DOCUMENT_TYPES)) + ")"
_FISCAL_NUMBER_PATTERN = _FISCAL_NUMBER_TYPE_PATTERN + "[0-9]{10}"


class AccountMove(models.Model):
    _name = "account.move"
    _inherit = ["account.move", "l10n_do_timbro.fiscal_projection"]

    _timbro_supported_document_codes = frozenset(SUPPORTED_DOCUMENT_TYPES)
    _timbro_adjustment_document_codes = frozenset({"33", "34"})
    _timbro_snapshot_fields = frozenset(
        {
            "timbro_special_regime_basis_kind",
            "timbro_special_regime_authority_reference",
            "timbro_exporter_kind",
            "timbro_export_authority_reference",
            "timbro_payment_type",
            "timbro_external_fiscal_number",
            "timbro_external_sequence_expires_on",
            "timbro_buyer_purchase_order_number",
        }
    )

    _timbro_additional_projected_fields = frozenset(
        {
            "timbro_prepared_database_uuid",
            "timbro_prepared_source_identity",
            "timbro_prepared_source_connection_id",
            "timbro_prepared_environment",
            "timbro_prepared_service_origin",
            "timbro_received_document_id",
            "timbro_source_id",
            "timbro_source_version",
        }
    )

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
        "Un comprobante recibido solo puede crear una factura de proveedor.",
    )

    timbro_source_id = fields.Char(string="Referencia enviada a Timbro", readonly=True, copy=False, index=True)
    timbro_prepared_source_identity = fields.Char(readonly=True, copy=False)
    timbro_prepared_database_uuid = fields.Char(readonly=True, copy=False)
    timbro_prepared_source_connection_id = fields.Char(readonly=True, copy=False)
    timbro_prepared_environment = fields.Char(readonly=True, copy=False)
    timbro_prepared_service_origin = fields.Char(readonly=True, copy=False)
    timbro_source_version = fields.Char(string="Versión enviada a Timbro", readonly=True, copy=False, default="v1")
    timbro_operation_status = fields.Selection(tracking=True)
    timbro_artifact_archive_status = fields.Selection(tracking=True)
    timbro_external_fiscal_number = fields.Char(
        string="e-NCF externo",
        copy=False,
        help="e-NCF de tu propio rango. Solo se usa si elegiste tu propia numeración.",
    )
    timbro_external_sequence_expires_on = fields.Date(
        string="Vencimiento del rango",
        copy=False,
        help="Fecha de vencimiento de tu rango de la DGII, cuando el tipo de comprobante la exige.",
    )
    timbro_external_numbering = fields.Boolean(compute="_compute_timbro_external_numbering")
    timbro_adjustment_correction = fields.Selection(
        [("cancel", "Cancel"), ("correct_text", "Correct text"), ("correct_amounts", "Correct amounts")],
        string="Correction type",
        copy=False,
    )
    timbro_adjustment_reason = fields.Char(string="Correction reason", copy=False)
    timbro_government_entity_kind = fields.Selection(
        [
            ("central_government", "Gobierno central"),
            ("decentralized_or_autonomous", "Descentralizada o autónoma"),
            ("social_security", "Seguridad social"),
            ("other_noncommercial_government", "Otra entidad gubernamental no comercial"),
        ],
        string="Entidad gubernamental",
        copy=False,
    )
    timbro_government_authority_reference = fields.Char(string="Referencia de autoridad gubernamental", copy=False)
    timbro_special_regime_basis_kind = fields.Selection(
        [
            ("special_law", "Ley especial"),
            ("ratified_contract", "Contrato ratificado"),
            ("ratified_agreement", "Acuerdo ratificado"),
        ],
        string="Base legal E44",
        copy=False,
    )
    timbro_special_regime_authority_reference = fields.Char(string="Referencia de autoridad E44", copy=False)
    timbro_exporter_kind = fields.Selection(
        [("national_exporter", "Exportador nacional"), ("free_zone_business", "Empresa de zona franca")],
        string="Clasificación de exportador E46",
        copy=False,
    )
    timbro_export_authority_reference = fields.Char(string="Referencia de autoridad E46", copy=False)
    timbro_payment_type = fields.Selection(
        [("1", "Efectivo"), ("2", "Crédito"), ("3", "Gratuito")],
        string="Tipo de pago Timbro",
        copy=False,
    )
    timbro_buyer_purchase_order_number = fields.Char(
        string="Customer PO reference",
        copy=False,
    )
    timbro_withholding_authority_reference = fields.Char(
        string="Referencia legal de retención",
        copy=False,
        help="Referencia legal explícita para la retención de pagos al exterior E47.",
    )

    _timbro_external_fiscal_number_format = models.Constraint(
        f"CHECK(timbro_external_fiscal_number IS NULL OR timbro_external_fiscal_number ~ '^{_FISCAL_NUMBER_PATTERN}$')",
        "El e-NCF debe tener el tipo de comprobante seguido de diez dígitos.",
    )
    _timbro_external_fiscal_number_company_unique = models.Constraint(
        "UNIQUE(company_id, timbro_external_fiscal_number)",
        "Ese e-NCF ya está en otra factura de este negocio.",
    )
    _timbro_fiscal_number_company_unique = models.Constraint(
        "UNIQUE(company_id, timbro_fiscal_number)",
        "Ese e-NCF ya está en otra factura de este negocio.",
    )
    _timbro_operation_company_unique = models.Constraint(
        "UNIQUE(company_id, timbro_operation_id)",
        "Esa emisión de Timbro ya pertenece a otra factura de este negocio.",
    )

    @api.constrains(
        "timbro_external_fiscal_number", "timbro_external_sequence_expires_on", "l10n_latam_document_type_id"
    )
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
                raise ValidationError(self.env._("El e-NCF debe empezar con el tipo de comprobante de la factura."))
            expiry = move.timbro_external_sequence_expires_on
            if expiry and not number:
                raise ValidationError(self.env._("Escribe el e-NCF antes de la fecha de vencimiento del rango."))
            if expiry and document_type in {"32", "34", "43"}:
                raise ValidationError(
                    self.env._(
                        "La Factura de Consumo (E32), la Nota de Crédito (E34) "
                        "y el Comprobante para Gastos Menores (E43) no llevan fecha de vencimiento del rango."
                    )
                )
            if (
                number
                and move.company_id.timbro_numbering_mode == "external"
                and document_type in {"31", "33", "41", "44", "45", "46", "47"}
                and not expiry
            ):
                raise ValidationError(
                    self.env._("Escribe la fecha de vencimiento de tu rango de la DGII para este tipo de comprobante.")
                )

    @api.depends("company_id.timbro_numbering_mode")
    def _compute_timbro_external_numbering(self):
        for move in self:
            move.timbro_external_numbering = move.company_id.timbro_numbering_mode == "external"

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get("default_timbro_external_fiscal_number") or any(
            values.get("timbro_external_fiscal_number") for values in vals_list
        ):
            self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro")
        moves = super().create(vals_list)
        if not self.env.context.get("l10n_do_timbro_capture_prepared_identity"):
            moves._timbro_capture_prepared_source_identity()
        return moves

    def write(self, vals):
        if "name" in vals:
            for move in self.filtered(lambda record: record.state == "posted" and record.timbro_source_id):
                if move.name == vals["name"]:
                    continue
                if not (
                    self.env.su
                    and self.env.context.get("l10n_do_timbro_internal_projection")
                    and move.name == f"* {move.id}"
                    and vals["name"] == move.timbro_fiscal_number
                ):
                    raise UserError(self.env._("The fiscal invoice number cannot be changed."))
        if vals.get("timbro_fiscal_number"):
            for move in self.filtered(lambda record: record._timbro_numbers_fiscal_document()):
                if not re.fullmatch(rf"E{move._timbro_document_code()}[0-9]{{10}}", vals["timbro_fiscal_number"]):
                    raise ValidationError(self.env._("The returned e-NCF does not match the invoice document type."))
        if "timbro_external_fiscal_number" in vals:
            number = vals["timbro_external_fiscal_number"]
            if number and not re.fullmatch(_FISCAL_NUMBER_PATTERN, number):
                raise ValidationError(self.env._("El e-NCF debe tener el tipo de comprobante seguido de diez dígitos."))
            changed = self.filtered(
                lambda move: (
                    move.state == "posted"
                    and move.timbro_external_fiscal_number != vals["timbro_external_fiscal_number"]
                )
            )
            if changed:
                raise UserError(self.env._("El e-NCF no se puede cambiar después de confirmar la factura."))
            self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro")
        if "timbro_external_sequence_expires_on" in vals:
            changed = self.filtered(
                lambda move: (
                    move.state == "posted"
                    and str(move.timbro_external_sequence_expires_on)
                    != str(vals["timbro_external_sequence_expires_on"])
                )
            )
            if changed:
                raise UserError(
                    self.env._("La fecha de vencimiento del rango no se puede cambiar después de confirmar la factura.")
                )
        if self._timbro_snapshot_fields.intersection(vals):
            accepted = self.filtered(
                lambda move: move.timbro_operation_status in {"accepted", "accepted_with_findings"}
            )
            if accepted:
                raise UserError(self.env._("Una factura aceptada por Timbro no se puede cambiar."))
        result = super().write(vals)
        if not self.env.context.get("l10n_do_timbro_capture_prepared_identity"):
            self._timbro_capture_prepared_source_identity()
        return result

    def _must_check_constrains_date_sequence(self):
        self.ensure_one()
        if self._timbro_numbers_fiscal_document() and not self.restrict_mode_hash_table:
            return False
        # An incoming e-NCF is the supplier's fiscal identity, with no encoded
        # accounting period. Native journal-date parsing would read E31 as a year.
        if (
            self.country_code == "DO"
            and self.journal_id.type == "purchase"
            and self.l10n_latam_use_documents
            and self.l10n_latam_document_type_id.code in self._timbro_supported_document_codes
            and re.fullmatch(_FISCAL_NUMBER_TYPE_PATTERN + " [0-9]{10}", self.name or "")
        ):
            return False
        return super()._must_check_constrains_date_sequence()

    def _l10n_do_fiscal_sale_document_types(self):
        return super()._l10n_do_fiscal_sale_document_types() | self._timbro_conditional_sale_document_types()

    def _l10n_do_fiscal_e_document_types(self):
        document_types = (
            self.env["l10n_latam.document.type"]
            .search(
                [
                    ("country_id.code", "=", "DO"),
                    ("code", "in", sorted(self._timbro_supported_document_codes)),
                ]
            )
            .filtered(lambda document_type: document_type.doc_code_prefix == f"E{document_type.code}")
        )
        return super()._l10n_do_fiscal_e_document_types() | document_types

    def _timbro_conditional_sale_document_types(self):
        partner = self.partner_id.commercial_partner_id
        DocumentType = self.env["l10n_latam.document.type"]
        codes = []
        if partner.timbro_e44_buyer_kind:
            codes.append("44")
        if partner._l10n_do_has_rnc():
            codes.append("45")
        if partner._timbro_is_foreign_buyer():
            codes.append("46")
        return DocumentType.union(DocumentType._timbro_for_code(code) for code in codes)

    def _timbro_document_code(self):
        self.ensure_one()
        return self.l10n_latam_document_type_id.code if self.l10n_latam_document_type_id else None

    def _timbro_numbers_fiscal_document(self):
        self.ensure_one()
        return self.country_code == "DO" and self.l10n_latam_use_documents and self._timbro_is_supported_document()

    @api.depends("timbro_fiscal_number")
    def _compute_name(self):
        externally_numbered = self.filtered(
            lambda move: (
                move.state == "posted" and move._timbro_numbers_fiscal_document() and not move.restrict_mode_hash_table
            )
        )
        result = super(AccountMove, self - externally_numbered)._compute_name()
        for move in externally_numbered:
            if not move.name or move.name == "/":
                move.name = f"* {move.id}"
            if (
                move.name == f"* {move.id}"
                and move.timbro_fiscal_number
                and not move.inalterable_hash
                and not move._get_violated_lock_dates(move.date, move._affect_tax_report())
            ):
                move.name = move.timbro_fiscal_number
        return result

    def _is_manual_document_number(self):
        if self._timbro_numbers_fiscal_document() and not self.restrict_mode_hash_table:
            return False
        return super()._is_manual_document_number()

    def _get_starting_sequence(self):
        # Secured journals hash the accounting name on posting, before Timbro
        # returns the legal number. Preserve that native inalterability contract.
        if self._timbro_numbers_fiscal_document() and self.restrict_mode_hash_table:
            prefix = "R" if self.journal_id.refund_sequence and self.is_refund() else ""
            return f"{prefix}{self.journal_id.code}/00000"
        return super()._get_starting_sequence()

    def _l10n_do_get_ncf(self):
        if self and self._timbro_is_supported_document():
            return self.timbro_fiscal_number or ""
        return super()._l10n_do_get_ncf()

    def _timbro_is_supported_document(self):
        self.ensure_one()
        if self.move_type in ("out_invoice", "out_refund"):
            return self._timbro_document_code() in self._timbro_supported_document_codes - {"41", "43", "47"}
        return self.move_type in ("in_invoice", "in_refund") and self._timbro_document_code() in {"41", "43", "47"}

    def _timbro_buyer_snapshot(self, partner):
        buyer_entity = partner.commercial_partner_id
        if not buyer_entity.vat and buyer_entity.timbro_fiscal_identity_kind != "foreign":
            return {"identity_kind": "anonymous"}
        if buyer_entity._timbro_is_foreign_buyer() and buyer_entity.vat:
            return {
                "identity_kind": buyer_entity.timbro_e44_buyer_kind or "foreign",
                "foreign_identifier": buyer_entity.vat,
                "legal_name": buyer_entity.name,
            }
        buyer = {
            "legal_name": buyer_entity.name,
            "tax_id": buyer_entity.vat,
        }
        if partner.email:
            buyer["email"] = partner.email
        if partner.contact_address or partner.street:
            buyer["address"] = partner.contact_address or partner.street
        return buyer

    def _timbro_source_identity(self):
        """Return the stored identity, namespaced for connection replacement."""
        self.ensure_one()
        if self.timbro_source_id:
            return self.timbro_source_id
        if self.timbro_prepared_source_identity:
            return self.timbro_prepared_source_identity
        company = self.company_id
        connection = company.timbro_source_connection_id or "unbound"
        return f"odoo:{company.id}:{company.timbro_environment}:{connection}:account.move:{self.id}"

    def _timbro_capture_prepared_source_identity(self):
        for move in self:
            if move.state != "draft" or move.timbro_prepared_source_identity:
                continue
            if not move._timbro_is_supported_document():
                continue
            company = move.company_id
            database_uuid = company._timbro_current_database_uuid()
            if (
                company.timbro_setup_state != "ready"
                or company.timbro_connection_state != "connected"
                or not company.timbro_source_connection_id
                or not company.timbro_environment
                or not company.timbro_database_uuid
                or company.timbro_database_uuid != database_uuid
                or not company._timbro_can_issue(move._timbro_document_code())
                or company._timbro_sending_blocker()
            ):
                continue
            move.sudo().with_context(
                l10n_do_timbro_internal_projection=True,
                l10n_do_timbro_capture_prepared_identity=True,
            ).write(
                {
                    "timbro_prepared_source_identity": move._timbro_source_identity(),
                    "timbro_prepared_database_uuid": database_uuid,
                    **{f"timbro_prepared_{name}": value for name, value in company._timbro_source_namespace().items()},
                }
            )

    def _timbro_source_namespace(self):
        self.ensure_one()
        if not self.timbro_prepared_source_identity:
            return self.company_id._timbro_source_namespace()
        namespace = {
            "source_connection_id": self.timbro_prepared_source_connection_id,
            "environment": self.timbro_prepared_environment,
            "service_origin": self.timbro_prepared_service_origin,
        }
        if not all(namespace.values()):
            raise UserError(
                self.env._(
                    "This draft has no saved Source connection. Review its original Timbro connection before posting"
                )
            )
        return namespace

    def _timbro_can_post_while_disconnected(self):
        self.ensure_one()
        company = self.company_id
        return bool(
            self.state == "draft"
            and self.timbro_prepared_source_identity
            and self.timbro_prepared_database_uuid
            and self.timbro_prepared_source_connection_id
            and self.timbro_prepared_environment
            and self.timbro_prepared_service_origin
            and self.timbro_prepared_source_identity.startswith(f"odoo:{company.id}:")
            and self.timbro_prepared_database_uuid == company._timbro_current_database_uuid()
            and company.timbro_connection_state == "not_connected"
            and not company.timbro_conflict_message
        )

    def _timbro_purchase_snapshot(self):
        """Map Community account.move seams for E41, E43, and E47 workflows."""
        document_type = self._timbro_document_code()
        lines = []
        weights = {"itbis": [], "income_tax": []}
        for line in self.invoice_line_ids.filtered(lambda candidate: candidate.display_type == "product"):
            taxes = line.tax_ids.flatten_taxes_hierarchy()
            withholding_taxes = taxes.filtered("timbro_withholding")
            base_taxes = taxes - withholding_taxes
            if len(base_taxes) > 1 or (base_taxes and not base_taxes.l10n_do_fiscal_tax_treatment):
                raise MappingError(
                    "tax_treatment_missing",
                    f"La línea «{line.name}» necesita un solo impuesto con tratamiento para la DGII, "
                    "además de sus retenciones",
                    "Ábrelo en Facturación › Configuración › Impuestos, elige su tratamiento o su retención "
                    "e inténtalo otra vez.",
                )
            treatment = base_taxes.l10n_do_fiscal_tax_treatment or "exempt"
            computed = self._timbro_tax_totals(line)
            itbis_withheld = -self._timbro_tax_amount(
                computed, withholding_taxes.filtered(lambda tax: tax.timbro_withholding == "itbis")
            )
            income_tax_withheld = -self._timbro_tax_amount(
                computed, withholding_taxes.filtered(lambda tax: tax.timbro_withholding == "income_tax")
            )
            if (
                document_type == "41"
                and treatment not in {"itbis_18", "itbis_16"}
                and not line.currency_id.is_zero(itbis_withheld)
            ):
                # Norma General 05-19, art. 7, párrafo II: exempt and zero-rated lines retain 0.00.
                raise MappingError(
                    "purchase_itbis_withholding_mismatch",
                    f"La línea «{line.name}» no lleva ITBIS y no puede tener retención de ITBIS",
                    "Quita la retención de ITBIS de esa línea e inténtalo otra vez.",
                )
            if document_type != "41" and not line.currency_id.is_zero(itbis_withheld):
                raise MappingError(
                    "itbis_withholding_not_applicable",
                    f"El tipo E{document_type} no admite retención de ITBIS",
                    "Quita la retención de ITBIS de la línea e inténtalo otra vez.",
                )
            if document_type == "43" and not line.currency_id.is_zero(income_tax_withheld):
                raise MappingError(
                    "income_tax_withholding_not_applicable",
                    "El Comprobante para Gastos Menores (E43) no admite retención de ISR",
                    "Quita la retención de ISR de la línea e inténtalo otra vez.",
                )
            weights["itbis"].append(itbis_withheld)
            weights["income_tax"].append(income_tax_withheld)
            lines.append(
                {
                    "source_line_id": str(line.id),
                    "description": line.name or line.product_id.display_name,
                    "item_codes": (
                        [{"type_code": "Interna", "code": line.product_id.default_code}]
                        if line.product_id and line.product_id.default_code
                        else []
                    ),
                    "item_kind": "service" if line.product_id.type == "service" else "good",
                    "measurement_unit": getattr(line, "timbro_measurement_unit", False) or "31",
                    "quantity": line.quantity,
                    "unit_price": self._timbro_purchase_unit_price(line, base_taxes, computed),
                    "tax_treatment": treatment,
                }
            )
        withheld = self._timbro_withheld_totals()
        rounding = self._timbro_cash_rounding()
        if document_type == "41" and not self.currency_id.is_zero(withheld["itbis"] - self._timbro_invoiced_itbis()):
            # Norma General 05-19, art. 7, párrafo II: E41 retains all invoiced ITBIS.
            raise MappingError(
                "purchase_itbis_withholding_mismatch",
                "El Comprobante de Compras (E41) debe retener el 100 % del ITBIS facturado",
                "Agrega a cada línea con ITBIS la retención del 100 %, por ejemplo «-100% ITBIS (R293-11)», "
                "o el grupo «10% Serv.».",
            )
        for kind, key in (("itbis", "itbis_withheld"), ("income_tax", "income_tax_withheld")):
            total = Decimal(str(withheld[kind])).quantize(Decimal("0.01"))
            shares = allocate_cumulatively(total, weights[kind])
            if sum(shares, Decimal("0")) != total:
                raise MappingError(
                    "withholding_lines_mismatch",
                    "Las retenciones de la factura no corresponden a ninguna de sus líneas",
                    "Pon cada retención en la línea que la origina e inténtalo otra vez.",
                )
            for line, share in zip(lines, shares, strict=True):
                line[key] = share
        currency = self.currency_id.name
        exchange_rate = None
        if currency != "DOP":
            if self.company_currency_id.name != "DOP":
                raise MappingError(
                    "company_currency_unsupported",
                    "Timbro necesita que la moneda de tu negocio sea el peso dominicano (DOP)",
                    "Cambia la moneda del negocio a DOP e inténtalo otra vez.",
                )
            exchange_rate = self.currency_id._get_conversion_rate(
                self.currency_id,
                self.company_currency_id,
                self.company_id,
                self.invoice_date or fields.Date.context_today(self),
            )
        return {
            "source_id": self._timbro_source_identity(),
            "source_version": self.timbro_source_version or "v1",
            "document_type": document_type,
            "currency": currency,
            "exchange_rate": exchange_rate,
            "internal_invoice_number": self.name,
            "internal_order_number": self.id,
            "amount_untaxed": self.currency_id.round(self.amount_untaxed - rounding["untaxed"]),
            "amount_tax": self.currency_id.round(
                self.amount_tax - rounding["tax"] + withheld["itbis"] + withheld["income_tax"]
            ),
            "amount_total": self.currency_id.round(
                self.amount_total - rounding["untaxed"] - rounding["tax"] + withheld["itbis"] + withheld["income_tax"]
            ),
            "lines": lines,
            "payment_type": self.timbro_payment_type
            or ("2" if document_type == "47" and self.invoice_payment_term_id else None),
            "payment_due": self.invoice_date_due if document_type == "47" and self.invoice_payment_term_id else None,
            "supplier": {
                "identity_number": self.partner_id.vat,
                "legal_name": self.partner_id.name,
                "email": self.partner_id.email,
                "address": self.partner_id.contact_address or self.partner_id.street,
                "municipality_code": self.partner_id.timbro_municipality_code,
                "province_code": self.partner_id.timbro_province_code,
                "internal_code": self.partner_id.ref,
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
            raise MappingError(
                "document_type_missing",
                "La factura no tiene un tipo de comprobante electrónico",
                "Elige el tipo de comprobante (E31 a E47) e inténtalo otra vez.",
            )
        purchase_order_number = self.timbro_buyer_purchase_order_number
        if purchase_order_number not in (False, None, ""):
            if not str(purchase_order_number).strip():
                raise MappingError(
                    "purchase_order_number_blank",
                    self.env._("The customer PO reference cannot be blank."),
                    self.env._("Enter a customer PO reference or clear the field."),
                )
            if document_type not in {"31", "34"} or self.move_type != (
                "out_refund" if document_type == "34" else "out_invoice"
            ):
                raise MappingError(
                    "purchase_order_number_unsupported",
                    self.env._(
                        "A customer PO reference is supported only for domestic E31 invoices and E34 credit notes."
                    ),
                    self.env._(
                        "Remove the customer PO reference or use a domestic buyer on an E31 invoice or E34 credit note."
                    ),
                )
        if document_type in {"41", "43", "47"}:
            return self._timbro_purchase_snapshot()
        buyer = self._timbro_buyer_snapshot(self.partner_id)
        if document_type == "44" and "identity_kind" not in buyer:
            buyer["identity_kind"] = "domestic"
        invoice_lines = self._timbro_invoice_lines()
        lines = []
        non_billable_net = 0
        non_billable_total = 0
        sign = -1 if self.move_type in ("out_refund", "in_refund") else 1
        for line in invoice_lines:
            additional_taxes = line.tax_ids.filtered(
                lambda tax: tax.l10n_do_fiscal_additional_tax != "none" or tax.timbro_special_regime_additional_code
            )
            if (
                any(tax.l10n_do_fiscal_additional_tax == "legal_tip" for tax in additional_taxes)
                and document_type == "44"
            ):
                raise MappingError(
                    "special_regime_additional_tax_ambiguous",
                    "En un Comprobante para Regímenes Especiales (E44) la propina legal debe llevar "
                    "su código de impuesto adicional",
                    "Elige el código de impuesto adicional de la línea e inténtalo otra vez.",
                )
            if document_type != "44" and any(tax.timbro_special_regime_additional_code for tax in additional_taxes):
                raise MappingError(
                    "additional_tax_unsupported",
                    "Los códigos de impuesto adicional de regímenes especiales solo se usan "
                    "en el Comprobante para Regímenes Especiales (E44)",
                    "Quítale ese código a la línea e inténtalo otra vez.",
                )
            legal_taxes = additional_taxes.filtered(lambda tax: tax.l10n_do_fiscal_additional_tax == "legal_tip")
            if len(legal_taxes) > 1 or any(
                tax.l10n_do_fiscal_additional_tax != "legal_tip"
                for tax in additional_taxes
                if not tax.timbro_special_regime_additional_code
            ):
                raise MappingError(
                    "additional_tax_unsupported",
                    "Una línea tiene más de una propina legal",
                    "Deja una sola propina legal por línea e inténtalo otra vez.",
                )
            base_taxes = line.tax_ids - additional_taxes
            treatments = base_taxes.mapped("l10n_do_fiscal_tax_treatment")
            treatment = treatments[0] if len(treatments) == 1 else None
            legal_tip = legal_taxes[:1]
            if legal_tip:
                if self.currency_id.name != "DOP":
                    raise MappingError(
                        "legal_tip_foreign_currency",
                        "La propina legal solo se admite en facturas en pesos dominicanos",
                        "Usa DOP o quita la propina legal e inténtalo otra vez.",
                    )
                if len(base_taxes) != 1 or treatments[0] not in {"itbis_18", "itbis_16", "zero_rated", "exempt"}:
                    raise MappingError(
                        "legal_tip_base_unsupported",
                        "La propina legal necesita una línea con un solo impuesto base",
                        "Usa en la línea un solo impuesto ITBIS 18 %, ITBIS 16 %, tasa cero o exento, "
                        "más la propina legal del 10 %, e inténtalo otra vez.",
                    )
                legal_tax = legal_tip[0]
                if (
                    legal_tax.amount_type != "percent"
                    or legal_tax.amount != 10
                    or legal_tax.price_include
                    or legal_tax.include_base_amount
                    or legal_tax.type_tax_use != "sale"
                ):
                    raise MappingError(
                        "legal_tip_configuration_invalid",
                        "La propina legal debe ser un impuesto de venta del 10 % que no esté incluido en el precio "
                        "ni cambie la base",
                        "Configura la propina legal como impuesto del 10 % sin incluir en el precio "
                        "ni afectar la base, e inténtalo otra vez.",
                    )
            if treatment == "non_billable":
                computed = self._timbro_tax_totals(line, base_taxes)
                if not line.currency_id.is_zero(computed["total_included"] - computed["total_excluded"]):
                    raise MappingError(
                        "non_billable_tax_mismatch",
                        "Una línea no facturable no puede llevar impuestos",
                        "Usa un impuesto de tasa cero en esa línea e inténtalo otra vez.",
                    )
                non_billable_net += sign * computed["total_excluded"]
                non_billable_total += sign * computed["total_included"]
            additional_codes = additional_taxes.filtered(lambda tax: tax.timbro_special_regime_additional_code).mapped(
                "timbro_special_regime_additional_code"
            )
            if len(additional_codes) > 2:
                raise MappingError(
                    "special_regime_additional_tax_invalid",
                    "Una línea del Comprobante para Regímenes Especiales (E44) admite hasta dos códigos "
                    "de impuesto adicional",
                    "Deja uno o dos códigos en la línea e inténtalo otra vez.",
                )
            self._timbro_assert_quantity(line)
            measurement_unit = getattr(line, "timbro_measurement_unit", False) or "43"
            unit_price, exact_price = discounted_unit_price(line.price_unit, line.discount)
            lines.append(
                {
                    "source_line_id": line.id,
                    "description": line.name or line.product_id.display_name,
                    "item_codes": (
                        [{"type_code": "Interna", "code": line.product_id.default_code}]
                        if line.product_id and line.product_id.default_code
                        else []
                    ),
                    "item_kind": "service" if line.product_id.type == "service" else "good",
                    "quantity": line.quantity,
                    "unit_price": unit_price,
                    "exact_unit_price": exact_price,
                    "tax_included": treatment in {"itbis_18", "itbis_16"}
                    and self._timbro_price_includes_tax(base_taxes),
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
                raise MappingError(
                    "affected_operation_not_accepted",
                    "La nota no está ligada a una factura aceptada por Timbro",
                    "Confirma la factura original, espera a que la acepten e inténtalo otra vez.",
                )
            affected_operation_id = affected_move.timbro_operation_id
            family_move = self._timbro_affected_family_move(affected_move)
            original_source_id = family_move.timbro_source_id
            original_source_version = family_move.timbro_source_version
            affected_document_type = family_move._timbro_document_code() if family_move else None
            if affected_document_type not in {"31", "32", "44", "45", "46"}:
                raise MappingError(
                    "affected_document_family_unsupported",
                    "La factura original no es una factura de venta que se pueda corregir",
                    "Relaciona la nota con una factura aceptada (E31, E32, E44, E45 o E46) e inténtalo otra vez.",
                )
            buyer = self._timbro_buyer_snapshot(family_move.partner_id)
            # E44 distinguishes a foreign diplomat on the original document.
            # E33/E34 use the common foreign-buyer shape while retaining the
            # accepted original operation as their authoritative reference.
            if buyer.get("identity_kind") == "foreign_diplomat":
                buyer["identity_kind"] = "foreign"
            if affected_document_type == "45":
                affected_government_entity_kind = family_move.timbro_government_entity_kind
                affected_government_authority_reference = family_move.timbro_government_authority_reference
        if purchase_order_number not in (False, None, ""):
            if buyer.get("identity_kind") not in (None, "domestic") or not buyer.get("tax_id"):
                raise MappingError(
                    "purchase_order_number_unsupported",
                    self.env._(
                        "A customer PO reference is supported only for domestic E31 invoices and E34 credit notes."
                    ),
                    self.env._(
                        "Remove the customer PO reference or use a domestic buyer on an E31 invoice or E34 credit note."
                    ),
                )
            buyer["purchase_order_number"] = purchase_order_number
        currency = self.currency_id.name
        exchange_rate = None
        if currency != "DOP":
            if self.company_currency_id.name != "DOP":
                raise MappingError(
                    "company_currency_unsupported",
                    "Timbro necesita que la moneda de tu negocio sea el peso dominicano (DOP)",
                    "Cambia la moneda del negocio a DOP e inténtalo otra vez.",
                )
            exchange_rate = self.currency_id._get_conversion_rate(
                self.currency_id,
                self.company_currency_id,
                self.company_id,
                self.invoice_date or fields.Date.context_today(self),
            )
        rounding = self._timbro_cash_rounding()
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
            "tax_rounding_method": self.company_id.tax_calculation_rounding_method,
            "amount_untaxed": self.currency_id.round(self.amount_untaxed - non_billable_net - rounding["untaxed"]),
            "amount_tax": self.currency_id.round(self.amount_tax - rounding["tax"]),
            "amount_total": self.currency_id.round(
                self.amount_total - non_billable_total - rounding["untaxed"] - rounding["tax"]
            ),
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
            "income_type": self.l10n_do_fiscal_income_type,
            "payment_type": self.timbro_payment_type or ("2" if self.invoice_payment_term_id else "1"),
            "withholding_basis": {
                "basis_kind": "dominican_source_income",
                "authority_reference": self.timbro_withholding_authority_reference,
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
            snapshot.update(
                {
                    "external_fiscal_number": self.timbro_external_fiscal_number,
                    "sequence_expires_on": self.timbro_external_sequence_expires_on,
                }
            )
        return snapshot

    def _timbro_price_includes_tax(self, taxes):
        """Return whether Odoo reads the line price as already containing its taxes."""
        return bool(taxes) and all(tax._is_price_included(self.document_tax_mode) for tax in taxes)

    def _timbro_purchase_unit_price(self, line, taxes, computed):
        """Return the purchase unit price; a price that includes its tax is sent net because purchases cannot say so."""
        if self._timbro_price_includes_tax(taxes):
            return net_unit_price_from_total(computed["total_excluded"], line.quantity, line.currency_id.rounding)
        return exact_unit_price(line.price_unit, line.discount, line.name or line.product_id.display_name)

    def _timbro_cash_rounding(self):
        """Return the cash-rounding amounts Odoo adds to the untaxed amount and to the tax."""
        rounding = {"untaxed": 0.0, "tax": 0.0}
        for line in self.line_ids.filtered(lambda candidate: candidate.display_type == "rounding"):
            rounding["tax" if line.tax_repartition_line_id else "untaxed"] += self.direction_sign * line.amount_currency
        return {kind: self.currency_id.round(amount) for kind, amount in rounding.items()}

    def _timbro_tax_amount(self, computed, taxes):
        """Sum Odoo's unrounded per-line amounts for the given (flattened) taxes."""
        return sum(tax["amount"] for tax in computed["taxes"] if tax["id"] in taxes.ids)

    def _timbro_invoiced_itbis(self):
        """Return the ITBIS booked on the move's tax lines."""
        return self.currency_id.round(
            sum(
                self.direction_sign * tax_line.amount_currency
                for tax_line in self.line_ids.filtered(lambda line: line.display_type == "tax")
                if tax_line.tax_line_id.l10n_do_fiscal_tax_treatment in {"itbis_18", "itbis_16"}
            )
        )

    def _timbro_withheld_totals(self):
        """Return the ITBIS and ISR withheld as booked on the move's tax lines."""
        totals = {"itbis": 0.0, "income_tax": 0.0}
        for tax_line in self.line_ids.filtered(lambda line: line.display_type == "tax"):
            kind = tax_line.tax_line_id.timbro_withholding
            if kind:
                totals[kind] -= self.direction_sign * tax_line.amount_currency
        return {kind: self.currency_id.round(amount) for kind, amount in totals.items()}

    def _timbro_assert_quantity(self, line):
        if line.quantity <= 0:
            raise MappingError(
                "invalid_quantity",
                "La cantidad de la línea debe ser mayor que cero",
                "Corrige la cantidad e inténtalo otra vez.",
            )

    def _timbro_tax_totals(self, line, taxes=None):
        """Return Odoo's discounted tax calculation for one invoice line."""
        self._timbro_assert_quantity(line)
        discounted_unit = line.price_unit * (1 - line.discount / 100)
        return (taxes if taxes is not None else line.tax_ids).compute_all(
            discounted_unit,
            currency=line.currency_id,
            quantity=line.quantity,
            product=line.product_id,
            partner=self.partner_id,
            is_refund=self.move_type in ("out_refund", "in_refund"),
            document_tax_mode=self.document_tax_mode,
        )

    def _timbro_issue_request(self, *, reconcile_totals=True):
        self.ensure_one()
        snapshot = self._timbro_snapshot()
        if reconcile_totals:
            if snapshot["document_type"] in TOTALS_CHECKED_DOCUMENT_TYPES:
                check_fiscal_totals(snapshot)
            else:
                check_unit_price_precision(snapshot)
        return build_issue_request(
            snapshot,
            numbering_mode=self.company_id.timbro_numbering_mode,
            reconcile_totals=reconcile_totals,
        )

    def _timbro_enqueue_issue(self):
        """Queue each posted move; a paid sale whose totals Timbro would compute differently is held, never refused."""
        Outbox = self.env["l10n_do_timbro.outbox"]
        for move in self.filtered(lambda record: record._timbro_is_supported_document() and record.state == "posted"):
            held = None
            try:
                request = move._timbro_issue_request()
            except MappingError as error:
                if error.code == "item_codes_invalid":
                    message = self.env._("The product reference cannot be used in an e-CF item code.")
                    action = self.env._(
                        "Use a nonblank reference of up to 35 characters containing only XML 1.0 characters "
                        "before issuing the invoice."
                    )
                    raise UserError(self.env._("%(message)s %(action)s", message=message, action=action)) from error
                if error.code not in HELD_FOR_REVIEW_ERROR_CODES or not self.env.context.get(
                    "l10n_do_timbro_hold_unreconciled_totals"
                ):
                    raise UserError(
                        self.env._("%(message)s. %(action)s", message=str(error), action=error.action)
                    ) from error
                held = error
                request = move._timbro_issue_request(reconcile_totals=False)
            outbox = Outbox.sudo()._create_from_move(move, request)
            source_id, _source_version = request_source_coordinate(request)
            move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
                {
                    "timbro_source_id": source_id,
                    "timbro_source_version": outbox.source_version,
                    "timbro_operation_status": "queued",
                }
            )
            if outbox.move_id != move:
                raise UserError(self.env._("La factura por enviar no pertenece a este negocio."))
            if held:
                outbox._hold_for_review(held)

    def _timbro_requires_posting_readiness(self):
        self.ensure_one()
        return not self._timbro_can_post_while_disconnected()

    def _timbro_assert_posting_readiness(self):
        refreshed = self.env["res.company"]
        for move in self.filtered(
            lambda record: record._timbro_is_supported_document() and record._timbro_requires_posting_readiness()
        ):
            company = move.company_id
            blocker = company._timbro_connection_blocker()
            if blocker:
                raise UserError(blocker)
            code = move._timbro_document_code()
            if (company._timbro_issuer_mismatch() or not company._timbro_can_issue(code)) and company not in refreshed:
                refreshed |= company
                company._timbro_refresh_readiness()
            blocker = company._timbro_sending_blocker()
            if blocker:
                raise UserError(blocker)
            if company.timbro_fiscal_readiness_state != "ready":
                raise UserError(
                    company.timbro_readiness_message
                    or self.env._("Completa la configuración de Timbro antes de confirmar facturas electrónicas.")
                )
            if not company._timbro_can_issue(code):
                raise UserError(
                    self.env._(
                        "Todavía no puedes emitir %(name)s (E%(code)s): falta el rango de numeración de la DGII.",
                        name=DOCUMENT_TYPE_NAMES[code],
                        code=code,
                    )
                )

    def _post(self, soft=True):
        self._timbro_assert_posting_readiness()
        self.filtered(
            lambda move: (
                move.state == "draft"
                and not move.posted_before
                and move._timbro_numbers_fiscal_document()
                and not move.restrict_mode_hash_table
            )
        ).name = False
        moves = super()._post(soft=soft)
        moves._timbro_enqueue_issue()
        return moves

    def action_timbro_check_status(self):
        self.check_access("write")
        Outbox = self.env["l10n_do_timbro.outbox"].sudo()
        for move in self:
            origin = self.env["account.move.send"]._timbro_fiscal_origin(move)
            if move.state != "posted" or not origin or not origin.timbro_source_id:
                raise UserError(self.env._("This invoice has no retained Timbro submission to check."))
            source = Outbox.search(
                [
                    ("company_id", "=", move.company_id.id),
                    ("source_id", "=", origin.timbro_source_id),
                    ("source_version", "=", origin.timbro_source_version),
                ],
                limit=1,
            )
            if not source or source._origin_record() != origin:
                raise UserError(self.env._("This invoice has no retained Timbro submission to check."))
            source._request_reconciliation()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "message": self.env._("The fiscal status check is scheduled. Refresh the invoice shortly."),
                "type": "info",
                "sticky": False,
            },
        }

    def action_timbro_retry(self):
        """Retry a rejected or blocked mapping without touching accepted fiscal documents."""
        for move in self:
            if move.timbro_fiscal_number or move.timbro_operation_status in {"accepted", "accepted_with_findings"}:
                raise UserError(self.env._("Una factura aceptada no se puede emitir otra vez."))
            if move.timbro_operation_status == "outcome_unknown":
                raise UserError(
                    self.env._(
                        "Esta factura está sin confirmar; revisa su estado en Timbro antes de intentarlo otra vez."
                    )
                )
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
        "Una línea recibida solo puede estar en una línea de factura de proveedor.",
    )

    timbro_measurement_unit = fields.Char(
        string="Unidad de medida para la DGII",
        default="43",
        copy=False,
        help="Código de unidad de la DGII para el Comprobante para Regímenes Especiales (E44) "
        "y la Factura de Exportación (E46).",
    )

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get("default_timbro_received_document_line_id") or any(
            "timbro_received_document_line_id" in values for values in vals_list
        ):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_projection"):
                raise AccessError(self.env._("Este vínculo lo actualiza solo la conexión con Timbro."))
        return super().create(vals_list)

    def write(self, values):
        if "timbro_received_document_line_id" in values:
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_projection"):
                raise AccessError(self.env._("Este vínculo lo actualiza solo la conexión con Timbro."))
        return super().write(values)


class ResPartner(models.Model):
    _inherit = "res.partner"

    timbro_municipality_code = fields.Char(
        string="Municipio (código DGII)",
        size=6,
        copy=False,
        help="Código de seis dígitos de la Tabla III de la DGII del proveedor, si está disponible.",
    )
    timbro_province_code = fields.Char(
        string="Provincia (código DGII)",
        size=6,
        copy=False,
        help="Código de seis dígitos de la Tabla III de la DGII del proveedor, si está disponible.",
    )

    timbro_fiscal_identity_kind = fields.Selection(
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
    timbro_e44_buyer_kind = fields.Selection(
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
        identity_kind = partner.timbro_fiscal_identity_kind or "automatic"
        return identity_kind == "foreign" or (
            identity_kind == "automatic" and bool(partner.country_id) and partner.country_id.code != "DO"
        )
