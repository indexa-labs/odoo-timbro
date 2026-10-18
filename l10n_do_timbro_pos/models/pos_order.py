# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import UTC

from odoo import api, fields, models
from odoo.addons.l10n_do_fiscal.models.res_partner import CONSUMER_IDENTITY_THRESHOLD_DOP
from odoo.addons.timbro.models.timbro_integration import DOMINICAN_TIME
from odoo.exceptions import UserError, ValidationError

# The printed e-CF names its type and modification code in words, as the DGII writes them (Informe Técnico e-CF,
# sections 6.1 and 18.2.1A); the point of sale issues these types.
ECF_DOCUMENT_NAMES = {
    "31": "Factura de Crédito Fiscal Electrónica",
    "32": "Factura de Consumo Electrónica",
    "34": "Nota de Crédito Electrónica",
    "44": "Comprobante Electrónico para Regímenes Especiales",
    "45": "Comprobante Electrónico Gubernamental",
    "46": "Comprobante Electrónico para Exportaciones",
}
MODIFICATION_DESCRIPTIONS = {
    "1": "Anula el NCF modificado",
    "2": "Corrige Texto del Comprobante Fiscal modificado",
    "3": "Corrige montos del NCF modificado",
    "4": "Reemplazo NCF emitido en contingencia",
}


class PosOrder(models.Model):
    _inherit = "pos.order"

    l10n_do_pos_fiscal_family = fields.Selection(
        selection_add=[("e", "E-series (e-CF)")],
        ondelete={"e": "set null"},
    )

    l10n_do_document_code = fields.Selection(
        selection=[
            ("31", "Factura de Crédito Fiscal (E31)"),
            ("32", "Factura de Consumo (E32)"),
            ("44", "Comprobante para Regímenes Especiales (E44)"),
            ("45", "Comprobante Gubernamental (E45)"),
            ("46", "Comprobante para Exportaciones (E46)"),
        ],
        string="Document Type",
        copy=False,
        readonly=True,
    )
    l10n_do_government_entity_kind = fields.Selection(
        selection=[
            ("central_government", "Central government"),
            ("decentralized_or_autonomous", "Decentralized or autonomous"),
            ("social_security", "Social security"),
            ("other_noncommercial_government", "Other non-commercial government entity"),
        ],
        string="Government Entity",
        copy=False,
        readonly=True,
    )
    l10n_do_government_authority_reference = fields.Char(
        string="Government Authority Reference",
        copy=False,
        readonly=True,
    )
    l10n_do_special_regime_basis_kind = fields.Selection(
        selection=[
            ("special_law", "Special law"),
            ("ratified_contract", "Ratified contract"),
            ("ratified_agreement", "Ratified agreement"),
        ],
        string="Legal Basis (Comprobante para Regímenes Especiales, E44)",
        copy=False,
        readonly=True,
    )
    l10n_do_special_regime_authority_reference = fields.Char(
        string="Authority Reference (Comprobante para Regímenes Especiales, E44)",
        copy=False,
        readonly=True,
    )
    l10n_do_exporter_kind = fields.Selection(
        selection=[
            ("national_exporter", "National exporter"),
            ("free_zone_business", "Free zone company"),
        ],
        string="Exporter Type (Comprobante para Exportaciones, E46)",
        copy=False,
        readonly=True,
    )
    l10n_do_export_authority_reference = fields.Char(
        string="Authority Reference (Comprobante para Exportaciones, E46)",
        copy=False,
        readonly=True,
    )
    timbro_fiscal_state = fields.Selection(
        selection=[
            ("commercial_paid", "No electronic invoice"),
            ("fiscal_pending", "Invoice in progress"),
            ("fiscal_issued", "Invoice issued"),
            ("fiscal_unknown", "Invoice unconfirmed"),
            ("action_required", "Invoice with a problem"),
        ],
        string="Electronic Invoice Status",
        compute="_compute_timbro_fiscal_state",
        store=True,
        readonly=True,
    )
    timbro_receipt_fiscal_number = fields.Char(
        string="Document e-NCF",
        compute="_compute_timbro_receipt_fiscal_number",
        readonly=True,
        copy=False,
    )
    timbro_receipt_identity = fields.Json(
        compute="_compute_timbro_receipt_identity",
        compute_sudo=True,
        help="What the accepted e-CF prints on the receipt: document, e-NCF, DGII QR link, security code, "
        "and signing time.",
    )

    @api.depends(
        "state",
        "l10n_do_pos_fiscal_family",
        "account_move",
        "account_move.timbro_invoice_status",
        "account_move.timbro_fiscal_number",
        "account_move.timbro_accepted_at",
        "account_move.timbro_xml_sha256",
        # The outbox writes the files status each time it archives, so a late signed XML settles the state.
        "account_move.timbro_files_status",
    )
    def _compute_timbro_fiscal_state(self):
        for order in self:
            status = order.account_move.timbro_invoice_status
            if order.state not in ("paid", "done"):
                order.timbro_fiscal_state = False
            elif order.l10n_do_pos_fiscal_family != "e":
                order.timbro_fiscal_state = "commercial_paid"
            elif status in {"accepted", "accepted_with_findings"}:
                # The ticket prints the factura from the signed XML, so the sale is issued once it is archived.
                issued = order._timbro_has_accepted_fiscal_identity() and order.account_move._timbro_signed_xml()
                order.timbro_fiscal_state = "fiscal_issued" if issued else "fiscal_pending"
            elif status == "outcome_unknown":
                order.timbro_fiscal_state = "fiscal_unknown"
            elif status in {"rejected", "authority_rejected", "intervention_required", "blocked"}:
                order.timbro_fiscal_state = "action_required"
            else:
                order.timbro_fiscal_state = "fiscal_pending"

    def _timbro_has_accepted_fiscal_identity(self):
        self.ensure_one()
        invoice = self.account_move
        return bool(
            invoice
            and invoice.timbro_source_id
            and invoice.timbro_invoice_id
            and invoice.timbro_fiscal_number
            and invoice.timbro_accepted_at
            and invoice.timbro_xml_sha256
        )

    def _l10n_do_pos_fiscal_series_is_unresolved(self):
        self.ensure_one()
        if self.l10n_do_pos_fiscal_family != "e" or self.state not in {"draft", "paid", "done", "invoiced"}:
            return super()._l10n_do_pos_fiscal_series_is_unresolved()
        accepted = self.account_move.timbro_invoice_status in {"accepted", "accepted_with_findings"}
        return not (accepted and self._timbro_has_accepted_fiscal_identity())

    @api.depends("timbro_fiscal_state", "account_move.timbro_fiscal_number")
    def _compute_timbro_receipt_fiscal_number(self):
        for order in self:
            order.timbro_receipt_fiscal_number = (
                order.timbro_fiscal_state == "fiscal_issued" and order.account_move.timbro_fiscal_number
            )

    @api.depends(
        "timbro_fiscal_state",
        "account_move.timbro_verification_url",
        "account_move.timbro_security_code",
        "account_move.timbro_signed_at",
        "account_move.timbro_xml_sha256",
    )
    def _compute_timbro_receipt_identity(self):
        for order in self:
            invoice = order.account_move
            # The buyer's copy is a factura only once the DGII accepts it, so nothing fiscal prints before.
            facts = (
                order.timbro_fiscal_state == "fiscal_issued"
                and invoice.timbro_verification_url
                and invoice._timbro_signed_facts()
            )
            if not facts:
                order.timbro_receipt_identity = False
                continue
            signed_at = invoice.timbro_signed_at
            number = invoice.timbro_fiscal_number
            order.timbro_receipt_identity = {
                **facts,
                "document": ECF_DOCUMENT_NAMES[number[1:3]],
                "number": number,
                "modification": MODIFICATION_DESCRIPTIONS.get(facts["modification_code"], False),
                "url": invoice.timbro_verification_url,
                "security_code": invoice.timbro_security_code,
                # The DGII prints the signing time in Dominican time, whatever the user's or server's time zone.
                "signed_at": signed_at
                and signed_at.replace(tzinfo=UTC).astimezone(DOMINICAN_TIME).strftime("%d-%m-%Y %H:%M:%S"),
                # Informe Técnico e-CF 18.2.2: an exempt good or service prints "E" left of its description.
                "exempt_lines": (order.lines & invoice._timbro_signed_exempt_lines().pos_order_line_id).mapped("uuid"),
            }

    def _get_mail_attachments(self, name, ticket, basic_ticket):
        """Mail an E-series sale's receipt image, plus the accepted e-CF PDF unless Timbro has taken its email."""
        attachments = super()._get_mail_attachments(name, ticket, basic_ticket)
        if self.l10n_do_pos_fiscal_family != "e" or not self.account_move:
            return attachments
        # Core renders its own invoice PDF right after the receipt images, which is not the printed representation.
        odoo_invoice = int(bool(ticket)) + int(bool(basic_ticket))
        self.env["ir.attachment"].browse(attachments.pop(odoo_invoice)[1]).unlink()
        invoice = self.account_move
        send = self.env["account.move.send"]
        accepted = invoice.timbro_invoice_status in {"accepted", "accepted_with_findings"}
        timbro_has_it = send._is_applicable_to_move("timbro", invoice) and invoice.timbro_delivery_state in {
            "pending",
            "submitted",
            "delivered",
        }
        if accepted and not timbro_has_it:
            if pdf := send._timbro_delivery_artifact(invoice, "pdf"):
                attachments.append((4, pdf.id))
        return attachments

    def _timbro_requires_consumer_identity(self):
        self.ensure_one()
        dop = self.env.ref("base.DOP")
        total_dop = self.currency_id._convert(
            self.amount_total,
            dop,
            self.company_id,
            fields.Date.to_date(self.date_order) or fields.Date.today(),
        )
        return dop.compare_amounts(total_dop, CONSUMER_IDENTITY_THRESHOLD_DOP) >= 0

    def write(self, vals):
        fiscal_identity_fields = {
            "partner_id",
            "fiscal_position_id",
            "l10n_do_document_code",
            "l10n_do_government_entity_kind",
            "l10n_do_government_authority_reference",
            "l10n_do_special_regime_basis_kind",
            "l10n_do_special_regime_authority_reference",
            "l10n_do_exporter_kind",
            "l10n_do_export_authority_reference",
        }
        requested = fiscal_identity_fields.intersection(vals)
        if requested:
            for order in self.filtered(lambda record: record.state != "draft"):
                current = order._convert_to_write({field: order[field] for field in requested})
                if any(current[field] != (vals[field] or False) for field in requested):
                    raise UserError(self.env._("A paid sale's fiscal data cannot be changed."))
        return super().write(vals)

    def action_pos_order_paid(self):
        self._timbro_validate_persisted_order()
        return super().action_pos_order_paid()

    def _generate_pos_order_invoice(self):
        defer_fiscal_pdf = any(order.l10n_do_pos_fiscal_family == "e" for order in self)
        return super(
            PosOrder,
            self.with_context(
                l10n_do_timbro_internal_projection=False,
                l10n_do_timbro_hold_unreconciled_totals=True,
                generate_pdf=(False if defer_fiscal_pdf else self.env.context.get("generate_pdf", True)),
            ),
        )._generate_pos_order_invoice()

    def _prepare_account_move_line_data_from_base_line(self, base_lines):
        entries = super()._prepare_account_move_line_data_from_base_line(base_lines)
        # The ticket finds each invoice line's sale line through this link to mark what the signed e-CF exempts.
        for entry in entries:
            line = entry["metadata"].get("line")
            if line and entry["account.move.line"].get("display_type") == "product":
                entry["account.move.line"]["pos_order_line_id"] = line.id
        return entries

    def _prepare_invoice_vals(self):
        vals = super()._prepare_invoice_vals()
        if len(self) == 1 and self.l10n_do_pos_fiscal_family == "e":
            if self.is_refund:
                original = self.refunded_order_id
                if (
                    not original
                    or not original.account_move
                    or original.account_move.timbro_invoice_status not in {"accepted", "accepted_with_findings"}
                ):
                    raise ValidationError(
                        self.env._(
                            "A Nota de Crédito (E34) can only be prepared from a return from the point of sale linked "
                            "to an accepted invoice."
                        )
                    )
                fiscal_lines = self._timbro_refund_fiscal_lines()
                if fiscal_lines:
                    document_type = self.env["l10n_latam.document.type"]._timbro_for_code("34")
                    vals.update(
                        {
                            "l10n_latam_document_type_id": document_type.id,
                            "reversed_entry_id": original.account_move.id,
                            "l10n_do_adjustment_correction": self._timbro_refund_correction_kind(),
                            # The DGII allows a 90-character reason.
                            "l10n_do_adjustment_reason": self.env._(
                                "Return of %(reference)s", reference=original.pos_reference or original.name
                            )[:90],
                        }
                    )
                else:
                    vals.update(
                        {
                            "l10n_latam_document_type_id": False,
                            "reversed_entry_id": original.account_move.id,
                        }
                    )
                return vals
            document_type = self.env["l10n_latam.document.type"]._timbro_for_code(self.l10n_do_document_code)
            vals["l10n_latam_document_type_id"] = document_type.id
            if self.l10n_do_document_code == "45":
                vals.update(
                    {
                        # The customer reference is the E45 purchase order number; a POS sale has none.
                        "ref": False,
                        "l10n_do_government_entity_kind": self.l10n_do_government_entity_kind,
                        "l10n_do_government_authority_reference": self.l10n_do_government_authority_reference,
                    }
                )
            elif self.l10n_do_document_code == "44":
                vals.update(
                    {
                        "l10n_do_special_regime_basis_kind": self.l10n_do_special_regime_basis_kind,
                        "l10n_do_special_regime_authority_reference": self.l10n_do_special_regime_authority_reference,
                    }
                )
            elif self.l10n_do_document_code == "46":
                vals.update(
                    {
                        "l10n_do_exporter_kind": self.l10n_do_exporter_kind,
                        "l10n_do_export_authority_reference": self.l10n_do_export_authority_reference,
                    }
                )
        return vals

    def _timbro_refund_fiscal_lines(self):
        self.ensure_one()
        return self.lines.filtered("refunded_orderline_id")

    def _timbro_refund_correction_kind(self):
        """Cancel only when this one note returns the whole original sale; earlier returns make it a correction."""
        self.ensure_one()
        original = self.refunded_order_id
        if not original:
            return "correct_amounts"
        returned = {}
        for line in self.lines.filtered("refunded_orderline_id"):
            returned[line.refunded_orderline_id] = returned.get(line.refunded_orderline_id, 0) + abs(line.qty)
        for line in original.lines:
            if line.product_uom_id.compare(returned.get(line, 0), abs(line.qty)) != 0:
                return "correct_amounts"
        return "cancel"
