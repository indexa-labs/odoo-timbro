# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging
import re
import uuid

from lxml import etree
from odoo import api, fields, models
from odoo.addons.timbro.models.client import error_text
from odoo.addons.timbro.models.timbro_integration import MODES
from odoo.exceptions import AccessError, RedirectWarning, UserError, ValidationError
from odoo.tools import format_date
from timbro_sdk import TimbroError

from ..mapping import (
    ADJUSTMENT_CORRECTIONS,
    ADJUSTMENT_DOCUMENT_TYPES,
    ANNULLABLE_PURCHASE_DOCUMENT_TYPES,
    EXPORTER_KINDS,
    HELD_FOR_REVIEW_ERROR_CODES,
    PURCHASE_DOCUMENT_TYPES,
    SUPPORTED_DOCUMENT_TYPES,
    MappingError,
    request_source_coordinate,
)
from .client import APPLICATION, mapping_error_text
from .projection import ACCEPTED_INVOICE_STATUSES

_logger = logging.getLogger(__name__)

_CONTINGENCY_NON_DRAFTABLE_STATUSES = (
    frozenset({"queued", "processing", "outcome_unknown", "intervention_required"}) | ACCEPTED_INVOICE_STATUSES
)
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
    _inherit = "account.move"

    _timbro_supported_document_codes = frozenset(SUPPORTED_DOCUMENT_TYPES)
    _timbro_adjustment_document_codes = ADJUSTMENT_DOCUMENT_TYPES
    _timbro_snapshot_fields = frozenset(
        {
            "l10n_do_special_regime_basis_kind",
            "l10n_do_special_regime_authority_reference",
            "l10n_do_exporter_kind",
            "l10n_do_export_authority_reference",
        }
    )
    _timbro_projected_fields = frozenset(
        {
            "timbro_invoice_id",
            "timbro_invoice_status",
            "timbro_mode",
            "timbro_fiscal_number",
            "timbro_accepted_at",
            "timbro_security_code",
            "timbro_signed_at",
            "timbro_verification_url",
            "timbro_delivery_id",
            "timbro_delivery_state",
            "timbro_delivery_email",
            "timbro_xml_status",
            "timbro_xml_sha256",
            "timbro_pdf_status",
            "timbro_pdf_sha256",
            "timbro_files_status",
            "timbro_last_error_code",
            "timbro_last_error_message",
            "timbro_last_attempt_at",
            "timbro_source_id",
            "timbro_source_version",
        }
    )

    timbro_invoice_id = fields.Char(readonly=True, copy=False)
    timbro_mode = fields.Selection(MODES, readonly=True, copy=False)
    timbro_invoice_status = fields.Selection(
        [
            ("not_queued", "Not sent"),
            ("queued", "Waiting to send"),
            ("processing", "Processing"),
            ("accepted", "Accepted"),
            ("accepted_with_findings", "Conditionally accepted"),
            ("rejected", "Rejected by Timbro"),
            ("authority_rejected", "Rejected by DGII"),
            ("outcome_unknown", "Awaiting DGII confirmation"),
            ("intervention_required", "Action required"),
            ("closed", "Closed in Timbro"),
            ("blocked", "Blocked"),
            ("imported", "Issued before Timbro"),
        ],
        string="e-CF Status",
        default="not_queued",
        readonly=True,
        copy=False,
        tracking=True,
    )
    timbro_fiscal_number = fields.Char(string="e-NCF", readonly=True, copy=False)
    timbro_accepted_at = fields.Datetime(string="Accepted On", readonly=True, copy=False)
    # The DGII requires these on every printed e-CF; Timbro returns them once the document is signed.
    timbro_security_code = fields.Char(string="Security Code", readonly=True, copy=False)
    timbro_signed_at = fields.Datetime(string="Digital Signature Date", readonly=True, copy=False)
    timbro_verification_url = fields.Char(string="DGII Verification Link", readonly=True, copy=False)
    timbro_delivery_id = fields.Char(readonly=True, copy=False)
    timbro_delivery_state = fields.Selection(
        [
            ("pending", "Pending"),
            ("submitted", "Sent"),
            ("delivered", "Delivered"),
            ("bounced", "Bounced"),
            ("failed", "Failed"),
            ("suppressed", "Not emailed"),
        ],
        string="e-CF Email",
        readonly=True,
        copy=False,
    )
    timbro_delivery_email = fields.Char(string="e-CF Emailed To", readonly=True, copy=False)
    timbro_xml_status = fields.Selection(
        [
            ("not_ready", "Not ready"),
            ("not_applicable", "Not applicable"),
            ("pending", "Pending"),
            ("ready", "Ready"),
            ("unavailable", "Unavailable"),
        ],
        string="Signed XML Status",
        default="not_ready",
        readonly=True,
        copy=False,
    )
    timbro_xml_sha256 = fields.Char(string="Signed XML SHA-256", readonly=True, copy=False)
    timbro_pdf_status = fields.Selection(
        [
            ("not_ready", "Not ready"),
            ("not_applicable", "Not applicable"),
            ("pending", "Pending"),
            ("ready", "Ready"),
            ("unavailable", "Unavailable"),
        ],
        string="PDF Status",
        default="not_ready",
        readonly=True,
        copy=False,
    )
    timbro_pdf_sha256 = fields.Char(string="PDF SHA-256", readonly=True, copy=False)
    timbro_files_status = fields.Selection(
        [
            ("not_ready", "Not ready"),
            ("pending", "Pending storage"),
            ("partial", "Partially stored"),
            ("ready", "Stored"),
            ("action_required", "Action required"),
        ],
        string="Fiscal Files Status",
        default="not_ready",
        readonly=True,
        copy=False,
        tracking=True,
    )
    timbro_last_error_code = fields.Char(string="Last Error Code", readonly=True, copy=False)
    timbro_last_error_message = fields.Text(string="Last Error", readonly=True, copy=False)
    timbro_last_attempt_at = fields.Datetime(string="Last Attempt", readonly=True, copy=False)
    timbro_source_id = fields.Char(string="Reference Sent to Timbro", readonly=True, copy=False)
    timbro_source_version = fields.Char(string="Version Sent to Timbro", readonly=True, copy=False, default="v1")
    l10n_do_adjustment_correction = fields.Selection(
        ADJUSTMENT_CORRECTIONS,
        string="Correction Type",
        copy=False,
        help="Filled from the credit or debit note wizard. Cancel reverses the whole invoice.",
    )
    l10n_do_adjustment_reason = fields.Char(
        string="Correction Reason", copy=False, help="Filled from the reason given in the credit or debit note wizard."
    )
    l10n_do_exporter_kind = fields.Selection(
        EXPORTER_KINDS,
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

    _timbro_fiscal_number_company_unique = models.UniqueIndex(
        "(company_id, timbro_fiscal_number) WHERE timbro_fiscal_number IS NOT NULL",
        "That e-NCF is already on another invoice of this company.",
    )
    _timbro_invoice_company_unique = models.UniqueIndex(
        "(company_id, timbro_invoice_id) WHERE timbro_invoice_id IS NOT NULL",
        "That Timbro issuance already belongs to another invoice of this company.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        protected = self._timbro_projected_fields
        defaults = self.default_get(list(protected))
        if any(self.env.context.get(f"default_{name}") for name in protected) or any(
            (vals[name] or False) != (defaults.get(name) or False)
            for vals in vals_list
            for name in protected.intersection(vals)
        ):
            if not (self.env.su and self.env.context.get("l10n_do_timbro_internal_projection")):
                raise AccessError(self.env._("Only the Timbro connection can update these fiscal details."))
        return super().create(vals_list)

    def write(self, vals):
        if self._timbro_projected_fields.intersection(vals):
            if not self.env.su or not self.env.context.get("l10n_do_timbro_internal_projection"):
                raise AccessError(self.env._("Only the Timbro connection can update these fiscal details."))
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
                if not re.fullmatch(
                    rf"E{move.l10n_latam_document_type_id_code}[0-9]{{10}}", vals["timbro_fiscal_number"]
                ):
                    raise ValidationError(self.env._("The returned e-NCF does not match the invoice document type."))
        accepted = self.filtered(lambda move: move.timbro_invoice_status in ACCEPTED_INVOICE_STATUSES)
        if accepted and (
            self._timbro_snapshot_fields.intersection(vals)
            # The customer reference is the purchase order number of an E45.
            or (
                "ref" in vals
                and any(
                    move.l10n_latam_document_type_id_code == "45"
                    and (move.ref or "").strip() != (vals["ref"] or "").strip()
                    for move in accepted
                )
            )
        ):
            raise UserError(self.env._("An invoice accepted by Timbro cannot be changed."))
        return super().write(vals)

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
        if self._timbro_numbers_fiscal_document():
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

    def _timbro_effective_mode(self):
        """Return the move's immutable Timbro mode, falling back to its latest outbox row."""
        self.ensure_one()
        if self.timbro_mode:
            return self.timbro_mode
        if not self.id:
            return False
        row = (
            self.env["l10n_do_timbro.outbox"]
            .sudo()
            .search([("company_id", "=", self.company_id.id), ("move_id", "=", self.id)], order="id desc", limit=1)
        )
        return row.mode or False

    def _timbro_is_e_document(self):
        self.ensure_one()
        prefix = (
            self.l10n_latam_document_type_id.doc_code_prefix
            or (self._l10n_do_get_ncf() or "")[:3]
            or (self.timbro_fiscal_number or "")[:3]
        )
        return prefix.strip().upper().startswith("E")

    def _l10n_do_dgii_report_eligibility(self):
        """Classify Timbro-managed e-CF moves for DGII returns; pass all others through."""
        self.ensure_one()
        if self._timbro_is_e_document():
            mode = self._timbro_effective_mode()
            status = self.timbro_invoice_status
            managed = bool(
                mode or self.timbro_invoice_id or self.timbro_source_id or (status and status != "not_queued")
            )
            if managed:
                if mode == "test":
                    return ("exclude", "test_mode")
                if status in ACCEPTED_INVOICE_STATUSES | {"imported"}:
                    return ("include", None)
                if status in {"rejected", "authority_rejected", "closed"}:
                    return ("exclude", status)
                return ("unresolved", status or "pending")
        return super()._l10n_do_dgii_report_eligibility()

    def _timbro_signed_xml(self):
        """The signed XML archived here for the e-CF Timbro projects; empty until it is archived."""
        self.ensure_one()
        if not self.timbro_xml_sha256:
            return self.env["ir.attachment"]
        return (
            self.env["ir.attachment"]
            .sudo()
            ._timbro_archived_file(self, "xml", self.timbro_invoice_id, self.timbro_xml_sha256)
        )

    def _timbro_signed_document(self):
        """The signed XML archived here, parsed; None until it is archived."""
        attachment = self._timbro_signed_xml()
        if not attachment:
            return None
        parser = etree.XMLParser(resolve_entities=False, no_network=True)
        return etree.fromstring(attachment.raw.content, parser=parser)

    def _timbro_signed_projection(self):
        """What a printed e-CF repeats from the signed XML archived here, as signed, and the lines it declares exempt.

        Both are empty until the XML is archived.
        """
        lines = self._timbro_invoice_lines()
        document = self._timbro_signed_document()
        if document is None:
            return {}, lines.browse()
        facts = {name: document.findtext(path) for name, path in SIGNED_FACT_PATHS.items()}
        # Timbro numbers the items in request order, one per snapshot line; a count mismatch fails closed.
        items = document.findall("DetallesItems/Item")
        exempt = lines.browse(
            [line.id for item, line in zip(items, lines, strict=True) if item.findtext("IndicadorFacturacion") == "4"]
        )
        return facts, exempt

    def _timbro_is_supported_document(self):
        self.ensure_one()
        code = self.l10n_latam_document_type_id_code
        if self.is_sale_document():
            return code in self._timbro_supported_document_codes - PURCHASE_DOCUMENT_TYPES
        if not self.is_purchase_document():
            return False
        # The credit note that annuls a purchase e-CF the business issued is the business's own e-CF too.
        return code in PURCHASE_DOCUMENT_TYPES or (
            self.move_type == "in_refund"
            and code == "34"
            and self.reversed_entry_id.l10n_latam_document_type_id_code in ANNULLABLE_PURCHASE_DOCUMENT_TYPES
        )

    def _timbro_source_identity(self):
        """Return the invoice reference Timbro deduplicates on: unique per database, company, and move."""
        self.ensure_one()
        if self.timbro_source_id:
            return self.timbro_source_id
        company = self.company_id
        return f"odoo:{company._timbro_current_database_uuid()}:{company.id}:account.move:{self.id}"

    def _timbro_enqueue_issue(self, replaces_invoice_id=None, *, reactivate_blocked=False):
        """Queue each posted move; a paid sale whose totals Timbro would compute differently is held, never refused."""
        Outbox = self.env["l10n_do_timbro.outbox"]
        enqueued = False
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
                if error.code not in HELD_FOR_REVIEW_ERROR_CODES or not self.env.context.get(
                    "l10n_do_timbro_hold_unreconciled_totals"
                ):
                    message, action = mapping_error_text(error, self.env)
                    raise UserError(self.env._("%(message)s. %(action)s", message=message, action=action)) from error
                held = error
                request = move._timbro_issue_request(reconcile_totals=False)
            outbox = Outbox.sudo()._create_from_move(move, request, replaces_invoice_id)
            if not held and reactivate_blocked and outbox.state == "blocked":
                if outbox.source_version != move.timbro_source_version:
                    raise UserError(
                        self.env._("This blocked submission belongs to an older version and cannot be retried.")
                    )
                outbox._request_reconciliation()
                outbox.invalidate_recordset(["state"])
                if outbox.state == "blocked":
                    raise UserError(self.env._("This refused submission cannot be retried in place."))
            enqueued = True
            source_id, _source_version = request_source_coordinate(request)
            values = {
                "timbro_source_id": source_id,
                "timbro_source_version": outbox.source_version,
                "timbro_invoice_status": "queued",
            }
            if outbox.mode and not move.timbro_mode:
                values["timbro_mode"] = outbox.mode
            move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(values)
            if outbox.move_id != move:
                raise UserError(self.env._("The queued invoice does not belong to this company."))
            if held:
                outbox._hold_for_review(held)
        if enqueued:
            self.env.ref("l10n_do_timbro.ir_cron_timbro_outbox_drain")._trigger()

    def _timbro_contingency_submission_blocker(self):
        """Return why a code-4 contingency replacement cannot be submitted or reissued in place, or False."""
        self.ensure_one()
        if not self._timbro_is_contingency_replacement():
            return False
        dates_to_check = [d for d in (self.date, self.invoice_date) if d]
        for check_date in dict.fromkeys(dates_to_check):
            if self._get_violated_lock_dates(check_date, self._affect_tax_report()):
                return self.env._(
                    "Cannot submit or reissue contingency replacement %(doc)s because the period of %(date)s is "
                    "locked.",
                    doc=self.display_name,
                    date=format_date(self.env, check_date),
                )
        if "l10n_do_dgii_reports.declaration" in self.env and self.invoice_date:
            anchor_id = self.company_id._l10n_do_tax_unit_anchor_id()
            unit_ids = self.company_id._l10n_do_tax_unit_company_ids()
            filed = (
                self.env["l10n_do_dgii_reports.declaration"]
                .sudo()
                .search_count(
                    [
                        ("company_id", "in", list(set(unit_ids) | {anchor_id})),
                        ("declaration_type", "in", ("607", "it1")),
                        ("period_year", "=", self.invoice_date.year),
                        ("period_month", "=", str(self.invoice_date.month)),
                        ("state", "=", "filed"),
                    ],
                    limit=1,
                )
            )
            if filed:
                return self.env._(
                    "Cannot submit or reissue contingency replacement %(doc)s because 607 or IT-1 for %(period)s is "
                    "already filed.",
                    doc=self.display_name,
                    period=self.invoice_date.strftime("%Y-%m"),
                )
        return False

    def _timbro_contingency_reissue_blocker(self):
        """Return why a closed code-4 contingency replacement cannot be reissued in place, or False."""
        return self._timbro_contingency_submission_blocker()

    def _timbro_reissue_closed(self, closed_invoice_id, *, automatic=False):
        """Issue the sale again under its next version, replacing the Invoice closed before the DGII received it."""
        self.ensure_one()
        if self.state != "posted":
            return
        if blocker := self._timbro_contingency_reissue_blocker():
            if automatic:
                return
            raise UserError(blocker)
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
            blocker = company._timbro_connection_blocker(APPLICATION)
            if blocker:
                raise move._timbro_settings_redirect(blocker)
            code = move.l10n_latam_document_type_id_code
            if not company._timbro_can_issue(code) and company not in refreshed:
                refreshed |= company
                company._timbro_refresh_readiness()
            if not company._timbro_can_issue():
                raise move._timbro_settings_redirect(
                    company._timbro_integration()._invoices_pending_message()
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

    def _l10n_do_fiscal_allows_zero_total(self):
        self.ensure_one()
        if self.move_type == "out_refund" and self.l10n_do_adjustment_correction == "correct_text":
            return True
        return super()._l10n_do_fiscal_allows_zero_total()

    def _post(self, soft=True):
        self._l10n_do_fiscal_assert_current_contingency_replacement()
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
            source = (
                move.state == "posted"
                and move.timbro_source_id
                and Outbox.search(
                    [("move_id", "=", move.id), ("source_version", "=", move.timbro_source_version)], limit=1
                )
            )
            if not source:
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
            if move.timbro_fiscal_number or move.timbro_invoice_status in ACCEPTED_INVOICE_STATUSES:
                raise UserError(self.env._("An accepted invoice cannot be issued again."))
            if move.timbro_invoice_status == "outcome_unknown":
                raise UserError(
                    self.env._("This invoice is unconfirmed. Check its status in Timbro before trying again.")
                )
            move._l10n_do_fiscal_assert_current_contingency_replacement()
            if blocker := move._timbro_contingency_submission_blocker():
                raise UserError(blocker)
        self._timbro_enqueue_issue(reactivate_blocked=True)
        return True

    def action_timbro_open_verification(self):
        self.ensure_one()
        return {"type": "ir.actions.act_url", "url": self.timbro_verification_url, "target": "new"}

    def _l10n_do_fiscal_check_contingency_draftable(self, *, cancelling=False):
        for move in self:
            if not move.sudo().l10n_do_contingency_origin_move_id or move.state != "posted":
                continue
            status = move.timbro_invoice_status
            if status in _CONTINGENCY_NON_DRAFTABLE_STATUSES:
                raise UserError(
                    self.env._(
                        "Cannot reset or cancel a code-4 contingency replacement e-CF while its Timbro status is "
                        "“%(status)s”.",
                        status=status,
                    )
                )
            if status == "blocked" and (move.timbro_fiscal_number or move.timbro_invoice_id):
                raise UserError(
                    self.env._(
                        "Cannot reset or cancel a code-4 contingency replacement e-CF that already has a Timbro "
                        "invoice or e-NCF."
                    )
                )
        return super()._l10n_do_fiscal_check_contingency_draftable(cancelling=cancelling)

    def _timbro_is_contingency_replacement(self):
        self.ensure_one()
        return bool(self.l10n_do_contingency_origin_move_id)

    def _timbro_accepted(self):
        """Run once when Timbro accepts this document's e-CF."""
        for move in self:
            orig = move.l10n_do_contingency_origin_move_id
            if not orig:
                continue
            if (
                orig.l10n_do_contingency_replacement_state == "accepted"
                and orig.l10n_do_contingency_replacement_ecf_id == move
            ):
                continue
            move._l10n_do_fiscal_assert_current_contingency_replacement()
            if move.timbro_accepted_at:
                accepted_on = fields.Datetime.context_timestamp(
                    move.with_context(tz="America/Santo_Domingo"), move.timbro_accepted_at
                ).date()
            else:
                accepted_on = move.company_id._l10n_do_fiscal_today()
            orig.sudo()._l10n_do_fiscal_link_contingency_replacement(move, accepted_on=accepted_on)

    def _timbro_write_delivery(self, delivery):
        self.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_delivery_id": delivery["id"],
                "timbro_delivery_state": delivery["state"],
                "timbro_delivery_email": delivery["recipientEmail"],
            }
        )

    def _timbro_deliver(self, email):
        """Ask Timbro to email this accepted e-CF, with its PDF and signed XML, to `email`."""
        self.ensure_one()
        if self._timbro_is_contingency_replacement():
            raise UserError(
                self.env._(
                    "This code-4 contingency replacement e-CF is for the DGII only and must not be sent to the "
                    "customer."
                )
            )
        try:
            delivery = self.company_id._timbro_client(application=APPLICATION).invoices.deliver(
                self.timbro_invoice_id,
                {"recipientEmail": email, "attachments": {"pdf": True, "xml": True}},
                # One key per request to send; the SDK reuses it on its own retries.
                idempotency_key=f"odoo:{self._name}:{self.id}:delivery:{uuid.uuid4()}",
            )
        except TimbroError as error:
            raise UserError(error_text(error, self.env)) from error
        self._timbro_write_delivery(delivery)

    def _timbro_refresh_delivery(self, delivery_id):
        """Record the latest outcome of this e-CF's email, as Timbro reports it."""
        self.ensure_one()
        if delivery_id != self.timbro_delivery_id:
            return
        try:
            delivery = self.company_id._timbro_client(application=APPLICATION).invoices.retrieve_delivery(
                self.timbro_invoice_id, delivery_id
            )
        except TimbroError as error:
            _logger.warning("Timbro delivery %s not read: %s", delivery_id, error)
            return
        self._timbro_write_delivery(delivery)

    def _timbro_sends(self):
        """Whether Timbro, not Odoo, emails this move's e-CF to the customer."""
        self.ensure_one()
        return bool(self.timbro_source_id) and self.company_id.timbro_ecf_sender == "timbro"

    def _timbro_delivery_artifact(self, kind):
        """The archived fiscal file of `kind` ("pdf" or "xml") that Timbro accepted for this move; empty until then."""
        self.ensure_one()
        if kind == "pdf":
            digest, status = self.timbro_pdf_sha256, self.timbro_pdf_status
        else:
            digest, status = self.timbro_xml_sha256, self.timbro_xml_status
        if not self.timbro_source_id or status != "ready" or not digest or not self.timbro_invoice_id:
            return self.env["ir.attachment"]
        return self.env["ir.attachment"]._timbro_archived_file(self, kind, self.timbro_invoice_id, digest)

    def _timbro_fiscal_delivery_blocker(self):
        """Why this move's e-CF cannot be sent yet, or False."""
        self.ensure_one()
        if self._timbro_is_contingency_replacement():
            return self.env._(
                "This code-4 contingency replacement e-CF is for the DGII only and must not be sent to the customer."
            )
        if not self.timbro_source_id:
            return False
        if self.timbro_invoice_status not in ACCEPTED_INVOICE_STATUSES:
            return self.env._("Timbro has not confirmed this e-CF. Check its status before sending the invoice.")
        if self._timbro_sends():
            # Timbro holds the signed files and attaches them itself.
            return False
        if not self._timbro_delivery_artifact("pdf"):
            return self.env._("Timbro accepted this e-CF, but its fiscal PDF is not archived yet.")
        if not self._timbro_delivery_artifact("xml"):
            return self.env._("Timbro accepted this e-CF, but its signed XML is not archived yet.")
        return False
