# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import re

from lxml import etree
from odoo import api, fields, models
from odoo.exceptions import RedirectWarning, UserError, ValidationError

from ..mapping import (
    HELD_FOR_REVIEW_ERROR_CODES,
    SUPPORTED_DOCUMENT_TYPES,
    MappingError,
    request_source_coordinate,
)
from .client import mapping_error_text

_FISCAL_NUMBER_TYPE_PATTERN = "E(" + "|".join(sorted(SUPPORTED_DOCUMENT_TYPES)) + ")"
# The e-CF fields the DGII requires on its printed representation (Informe Técnico e-CF, section 18.2.1).
SIGNED_FACT_PATHS = {
    "expires_on": "Encabezado/IdDoc/FechaVencimientoSecuencia",
    "issuer_tax_id": "Encabezado/Emisor/RNCEmisor",
    "issuer_name": "Encabezado/Emisor/RazonSocialEmisor",
    "issuer_trade_name": "Encabezado/Emisor/NombreComercial",
    "issuer_address": "Encabezado/Emisor/DireccionEmisor",
    "issued_on": "Encabezado/Emisor/FechaEmision",
    "buyer_tax_id": "Encabezado/Comprador/RNCComprador",
    "buyer_name": "Encabezado/Comprador/RazonSocialComprador",
    "modified_number": "InformacionReferencia/NCFModificado",
    "modification_code": "InformacionReferencia/CodigoModificacion",
}


class AccountMove(models.Model):
    _name = "account.move"
    _inherit = ["account.move", "l10n_do_timbro.document_mixin"]

    _timbro_supported_document_codes = frozenset(SUPPORTED_DOCUMENT_TYPES)
    _timbro_adjustment_document_codes = frozenset({"33", "34"})
    _timbro_snapshot_fields = frozenset(
        {
            "l10n_do_special_regime_basis_kind",
            "l10n_do_special_regime_authority_reference",
            "l10n_do_exporter_kind",
            "l10n_do_export_authority_reference",
        }
    )

    _timbro_additional_projected_fields = frozenset({"timbro_source_id", "timbro_source_version"})

    timbro_source_id = fields.Char(string="Reference Sent to Timbro", readonly=True, copy=False, index=True)
    timbro_source_version = fields.Char(string="Version Sent to Timbro", readonly=True, copy=False, default="v1")
    timbro_invoice_status = fields.Selection(tracking=True)
    timbro_files_status = fields.Selection(tracking=True)
    l10n_do_adjustment_correction = fields.Selection(
        [("cancel", "Cancel"), ("correct_text", "Correct Text"), ("correct_amounts", "Correct Amounts")],
        string="Correction Type",
        copy=False,
        help="Filled from the credit or debit note wizard. Cancel reverses the whole invoice.",
    )
    l10n_do_adjustment_reason = fields.Char(
        string="Correction Reason", copy=False, help="Filled from the reason given in the credit or debit note wizard."
    )
    l10n_do_government_entity_kind = fields.Selection(
        [
            ("central_government", "Central government"),
            ("decentralized_or_autonomous", "Decentralized or autonomous"),
            ("social_security", "Social security"),
            ("other_noncommercial_government", "Other noncommercial government entity"),
        ],
        string="Government Entity",
        compute="_compute_l10n_do_government_eligibility",
        store=True,
        readonly=False,
        copy=False,
    )
    l10n_do_government_authority_reference = fields.Char(
        string="Government Authority Reference",
        compute="_compute_l10n_do_government_eligibility",
        store=True,
        readonly=False,
        copy=False,
    )
    l10n_do_special_regime_basis_kind = fields.Selection(
        [
            ("special_law", "Special law"),
            ("ratified_contract", "Ratified contract"),
            ("ratified_agreement", "Ratified agreement"),
        ],
        string="Legal Basis (Comprobante para Regímenes Especiales, E44)",
        copy=False,
    )
    l10n_do_special_regime_authority_reference = fields.Char(
        string="Authority Reference (Comprobante para Regímenes Especiales, E44)", copy=False
    )
    l10n_do_exporter_kind = fields.Selection(
        [("national_exporter", "National exporter"), ("free_zone_business", "Free zone company")],
        string="Exporter Type (Comprobante para Exportaciones, E46)",
        copy=False,
    )
    l10n_do_export_authority_reference = fields.Char(
        string="Authority Reference (Comprobante para Exportaciones, E46)", copy=False
    )
    l10n_do_withholding_authority_reference = fields.Char(
        string="Withholding Legal Reference (Comprobante para Pagos al Exterior, E47)",
        copy=False,
        help="Explicit legal reference for the withholding on the Comprobante para Pagos al Exterior (E47).",
    )

    _timbro_fiscal_number_company_unique = models.Constraint(
        "UNIQUE(company_id, timbro_fiscal_number)",
        "That e-NCF is already on another invoice of this company.",
    )
    _timbro_invoice_company_unique = models.Constraint(
        "UNIQUE(company_id, timbro_invoice_id)",
        "That Timbro issuance already belongs to another invoice of this company.",
    )

    def write(self, vals):
        if "name" in vals:
            for move in self.filtered(lambda record: record.state == "posted" and record.timbro_source_id):
                if move.name == vals["name"]:
                    continue
                if not (
                    self.env.su
                    and self.env.context.get("l10n_do_timbro_internal_projection")
                    and (
                        (move.name == f"* {move.id}" and vals["name"] == move.timbro_fiscal_number)
                        # A closed e-NCF never reached the DGII, so the reissued sale waits for its next one.
                        or (move.timbro_invoice_status == "closed" and vals["name"] == f"* {move.id}")
                    )
                ):
                    raise UserError(self.env._("The fiscal invoice number cannot be changed."))
        if vals.get("timbro_fiscal_number"):
            for move in self.filtered(lambda record: record._timbro_numbers_fiscal_document()):
                if not re.fullmatch(rf"E{move._l10n_do_document_code()}[0-9]{{10}}", vals["timbro_fiscal_number"]):
                    raise ValidationError(self.env._("The returned e-NCF does not match the invoice document type."))
        accepted = self.filtered(lambda move: move.timbro_invoice_status in {"accepted", "accepted_with_findings"})
        if accepted and (
            self._timbro_snapshot_fields.intersection(vals)
            # The customer reference is the purchase order number of an E45.
            or (
                "ref" in vals
                and any(
                    move._l10n_do_document_code() == "45" and (move.ref or "").strip() != (vals["ref"] or "").strip()
                    for move in accepted
                )
            )
        ):
            raise UserError(self.env._("An invoice accepted by Timbro cannot be changed."))
        return super().write(vals)

    @api.depends("partner_id", "l10n_latam_document_type_id")
    def _compute_l10n_do_government_eligibility(self):
        # A draft E45 takes them from its customer when the type or the customer changes; the user can override them.
        for move in self:
            if move.state == "draft" and move.partner_id and move._l10n_do_document_code() == "45":
                kind, reference = move.partner_id._l10n_do_government_eligibility()
                move.l10n_do_government_entity_kind = kind
                move.l10n_do_government_authority_reference = reference
            else:
                move.l10n_do_government_entity_kind = move.l10n_do_government_entity_kind
                move.l10n_do_government_authority_reference = move.l10n_do_government_authority_reference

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
        DocumentType = self.env["l10n_latam.document.type"]
        if not self.partner_id:
            return DocumentType
        prefixes = self.partner_id._l10n_do_document_prefixes("e")
        codes = sorted(prefix[1:] for prefix in prefixes if prefix not in {"E31", "E32"})
        return DocumentType.union(DocumentType._timbro_for_code(code) for code in codes)

    def _l10n_do_document_code(self):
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

    def _timbro_signed_xml(self):
        """The signed XML archived here for the e-CF Timbro projects; empty until it is archived."""
        self.ensure_one()
        if not self.timbro_xml_sha256:
            return self.env["ir.attachment"]
        return (
            self.env["ir.attachment"]
            .sudo()
            .search(
                [
                    ("res_model", "=", self._name),
                    ("res_id", "=", self.id),
                    ("timbro_file_kind", "=", "xml"),
                    ("timbro_file_sha256", "=", self.timbro_xml_sha256),
                ],
                limit=1,
            )
        )

    def _timbro_signed_document(self):
        """The signed XML archived here, parsed; None until it is archived."""
        attachment = self._timbro_signed_xml()
        if not attachment:
            return None
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        return etree.fromstring(attachment.raw.content, parser=parser)

    def _timbro_signed_facts(self):
        """What a printed e-CF repeats from the signed XML archived here, as signed; empty until it is archived."""
        document = self._timbro_signed_document()
        if document is None:
            return {}
        return {name: document.findtext(path) for name, path in SIGNED_FACT_PATHS.items()}

    def _timbro_signed_exempt_lines(self):
        """The invoice lines the signed XML archived here declares exempt; none until it is archived."""
        lines = self._timbro_invoice_lines()
        document = self._timbro_signed_document()
        if document is None:
            return lines.browse()
        # Timbro numbers the items in request order, one per snapshot line; a count mismatch fails closed.
        items = document.findall("DetallesItems/Item")
        return lines.browse(
            [line.id for item, line in zip(items, lines, strict=True) if item.findtext("IndicadorFacturacion") == "4"]
        )

    def _timbro_is_supported_document(self):
        self.ensure_one()
        if self.move_type in ("out_invoice", "out_refund"):
            return self._l10n_do_document_code() in self._timbro_supported_document_codes - {"41", "43", "47"}
        return self.move_type in ("in_invoice", "in_refund") and self._l10n_do_document_code() in {"41", "43", "47"}

    def _timbro_source_identity(self):
        """Return the invoice reference Timbro deduplicates on: unique per database, company, and move."""
        self.ensure_one()
        if self.timbro_source_id:
            return self.timbro_source_id
        company = self.company_id
        return f"odoo:{company._timbro_current_database_uuid()}:{company.id}:account.move:{self.id}"

    def _timbro_enqueue_issue(self, replaces_invoice_id=None):
        """Queue each posted move; a paid sale whose totals Timbro would compute differently is held, never refused."""
        Outbox = self.env["l10n_do_timbro.outbox"]
        for move in self.filtered(
            lambda record: (
                record._timbro_is_supported_document()
                and record.state == "posted"
                and record.timbro_invoice_status != "imported"
            )
        ):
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
                    message, action = mapping_error_text(error, self.env)
                    raise UserError(self.env._("%(message)s. %(action)s", message=message, action=action)) from error
                held = error
                request = move._timbro_issue_request(reconcile_totals=False)
            outbox = Outbox.sudo()._create_from_move(move, request, replaces_invoice_id)
            source_id, _source_version = request_source_coordinate(request)
            move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
                {
                    "timbro_source_id": source_id,
                    "timbro_source_version": outbox.source_version,
                    "timbro_invoice_status": "queued",
                }
            )
            if outbox.move_id != move:
                raise UserError(self.env._("The queued invoice does not belong to this company."))
            if held:
                outbox._hold_for_review(held)

    def _timbro_reissue_closed(self, closed_invoice_id):
        """Issue the sale again under its next version, replacing the Invoice closed before the DGII received it."""
        self.ensure_one()
        if self.state != "posted":
            return
        closed_fiscal_number = self.timbro_fiscal_number
        values = {
            "timbro_source_version": f"v{int(self.timbro_source_version.removeprefix('v')) + 1}",
            "timbro_invoice_id": False,
            "timbro_fiscal_number": False,
        }
        if (
            self.name == closed_fiscal_number
            and not self.inalterable_hash
            and not self._get_violated_lock_dates(self.date, self._affect_tax_report())
        ):
            values["name"] = f"* {self.id}"
        # The closed e-NCF stays until the replacement is queued, so a sale that no longer maps is retried whole.
        with self.env.cr.savepoint():
            self.sudo().with_context(l10n_do_timbro_internal_projection=True).write(values)
            self.message_post(
                body=self.env._(
                    "e-NCF %(fiscal_number)s was closed in Timbro before it reached the DGII. "
                    "Odoo is issuing this invoice again with a new e-NCF.",
                    fiscal_number=closed_fiscal_number,
                )
            )
            self._timbro_enqueue_issue(closed_invoice_id)

    def _timbro_import_issued_document(
        self, fiscal_number, *, security_code=None, signed_at=None, accepted_at=None, verification_url=None
    ):
        """Record an e-CF that another issuer numbered before the company used Timbro.

        The draft keeps that e-NCF when posted, and Timbro never receives it.
        """
        for move in self:
            if move.state != "draft" or not move._timbro_is_supported_document():
                raise UserError(self.env._("Only a draft electronic document can be recorded as issued before Timbro."))
        self.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_invoice_status": "imported",
                "timbro_fiscal_number": fiscal_number,
                "timbro_security_code": security_code,
                "timbro_signed_at": signed_at,
                "timbro_accepted_at": accepted_at,
                "timbro_verification_url": verification_url,
            }
        )

    def _timbro_requires_posting_readiness(self):
        self.ensure_one()
        return self.timbro_invoice_status != "imported"

    def _timbro_settings_redirect(self, message):
        """Why an e-CF cannot be confirmed yet, with a button to the Timbro settings that fix it."""
        return RedirectWarning(
            message,
            self.env.ref("account.action_account_config")._get_action_dict(),
            self.env._("Open Timbro settings"),
        )

    def _timbro_assert_posting_readiness(self):
        refreshed = self.env["res.company"]
        for move in self.filtered(
            lambda record: record._timbro_is_supported_document() and record._timbro_requires_posting_readiness()
        ):
            company = move.company_id
            blocker = company._timbro_invoicing_blocker()
            if blocker:
                raise move._timbro_settings_redirect(blocker)
            code = move._l10n_do_document_code()
            if not company._timbro_can_issue(code) and company not in refreshed:
                refreshed |= company
                company._timbro_refresh_readiness()
            if not company._timbro_can_issue():
                raise move._timbro_settings_redirect(
                    company._timbro_integration().invoices_status_message
                    or self.env._("Finish the Timbro setup before confirming electronic invoices.")
                )
            if not company._timbro_can_issue(code):
                raise UserError(
                    self.env._(
                        "Timbro cannot issue this document type yet (%(document)s). "
                        "Finish its setup in Timbro and try again.",
                        document=self.env["l10n_latam.document.type"]._timbro_for_code(code).name,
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
            if not source or source.move_id != origin:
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
            if move.timbro_fiscal_number or move.timbro_invoice_status in {"accepted", "accepted_with_findings"}:
                raise UserError(self.env._("An accepted invoice cannot be issued again."))
            if move.timbro_invoice_status == "outcome_unknown":
                raise UserError(
                    self.env._("This invoice is unconfirmed. Check its status in Timbro before trying again.")
                )
        self._timbro_enqueue_issue()
        return True
