# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import uuid
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import UserError
from timbro_invoices import AuthenticationError, TimbroError

from ..mapping import build_issue_request
from .client import error_text
from .company import TIMBRO_WORKSPACE_URL
from .projection import normalize_projection
from .setup_progress import MODES

# Portal Timbro screens that resolve a requirement.
ONBOARDING = "/onboarding"
BUSINESS_SETTINGS = "/settings/business?tab=invoicing"
SEQUENCES = "/invoices/sequences"
HELP = "/onboarding/help"
# A burst of invoice events checks the business once, not once per event.
WEBHOOK_REFRESH_INTERVAL = timedelta(minutes=1)
TEST_INVOICE_STATUSES = {
    "accepted": "accepted",
    "accepted_with_findings": "accepted",
    "processing": "processing",
    "outcome_unknown": "processing",
    "rejected": "rejected",
    "authority_rejected": "rejected",
    "intervention_required": "action_required",
}


class ResCompanyChecklist(models.Model):
    _inherit = "res.company"

    timbro_setup_progress = fields.Json(string="Setup progress", readonly=True, copy=False)
    timbro_test_invoice = fields.Json(string="Test invoice", readonly=True, copy=False)
    timbro_setup_checklist = fields.Html(
        string="Setup checklist", compute="_compute_timbro_setup_checklist", sanitize=False
    )

    @api.depends("timbro_setup_progress", "timbro_test_invoice")
    @api.depends_context("lang")
    def _compute_timbro_setup_checklist(self):
        for company in self:
            company.timbro_setup_checklist = (
                self.env["ir.qweb"]._render(
                    "l10n_do_timbro.setup_checklist",
                    {
                        "sections": company._timbro_checklist_sections(),
                        "test_invoice": company._timbro_test_invoice_summary(),
                    },
                )
                if company.timbro_setup_progress
                else False
            )

    def _timbro_checklist_sections(self):
        self.ensure_one()
        titles = {"test": self.env._("Test mode (TesteCF)"), "live": self.env._("Live mode")}
        return [
            {
                "mode": mode,
                "title": titles[mode],
                "ready": self.timbro_setup_progress[mode]["status"] == "active",
                "items": [
                    self._timbro_checklist_item(mode, item) for item in self.timbro_setup_progress[mode]["items"]
                ],
            }
            for mode in MODES
        ]

    def _timbro_checklist_item(self, mode, item):
        """The words and the Portal Timbro link of one missing requirement."""
        env = self.env
        code, reasons = item["code"], item["reasons"]
        certificate_missing = not reasons or "signing_certificate_missing" in reasons
        copy = {
            "commercial_name_required": (
                env._("Add your business's commercial name"),
                env._("The DGII prints it on every e-CF."),
                ONBOARDING,
            ),
            "address_required": (
                env._("Add your business address"),
                env._("The DGII prints it on every e-CF."),
                ONBOARDING,
            ),
            "location_required": (
                env._("Choose your business's municipality"),
                env._("The DGII prints its official location code on every e-CF."),
                ONBOARDING,
            ),
            "phone_required": (
                env._("Add your business phone"),
                env._("The DGII prints it on every e-CF."),
                ONBOARDING,
            ),
            "default_income_type_required": (
                env._("Choose your default income type"),
                env._("It is the income type of the e-CF that do not say another."),
                ONBOARDING,
            ),
            "contact_email_verification_required": (
                env._("Confirm your contact email"),
                env._("Timbro needs a confirmed email to put on your e-CF."),
                ONBOARDING,
            ),
            "fiscal_details_rejected": (
                env._("Correct your fiscal details"),
                env._("Timbro could not use the details you saved to issue e-CF."),
                ONBOARDING,
            ),
            "legal_issuer_profile_required": (
                env._("Complete your fiscal details"),
                env._("Timbro cannot issue e-CF until your business details are complete."),
                ONBOARDING,
            ),
            "taxpayer_registration_required": (
                env._("Check your RNC with the DGII"),
                env._("The DGII directory does not list your RNC as registered and active."),
                ONBOARDING,
            ),
            "signing_certificate_required": (
                env._("Upload your signing certificate")
                if certificate_missing
                else env._("Replace your signing certificate"),
                env._("Timbro signs each e-CF with your digital certificate. Upload it in Timbro, never in Odoo."),
                ONBOARDING if certificate_missing else BUSINESS_SETTINGS,
            ),
            "signing_certificate_expiring": (
                env._("Replace your signing certificate before it expires"),
                env._("Without a valid certificate, Timbro cannot sign your e-CF."),
                BUSINESS_SETTINGS,
            ),
            "sequence_required": (
                env._("Record your e-NCF sequences"),
                env._(
                    "Request them in the DGII's Oficina Virtual and record them in Timbro. Each e-CF type has its own."
                ),
                SEQUENCES,
            ),
            "sequence_confirmation_pending": (
                env._("The DGII has not confirmed your sequences yet"),
                env._("Nothing to do now. Timbro checks again by itself."),
                SEQUENCES,
            ),
            "test_fiscal_document_rejected": (
                env._("The DGII rejected the test e-CF"),
                env._("Correct what it says in Timbro."),
                ONBOARDING,
            ),
            "test_fiscal_document_pending": (
                env._("The DGII has not answered the test e-CF yet"),
                env._("Nothing to do now. Timbro checks again by itself."),
                None,
            ),
            "test_fiscal_document_send_pending": (
                env._("Timbro is about to send the test e-CF"),
                env._("Nothing to do now. Timbro sends it by itself."),
                None,
            ),
            "test_fiscal_document_operator_required": (
                env._("The test e-CF needs help from Timbro"),
                env._("Ask for help in Timbro."),
                HELP,
            ),
            "fiscal_binding_pending": (
                env._("Timbro is connecting your business with the DGII"),
                env._("Nothing to do now. Timbro keeps trying by itself."),
                None,
            ),
            "legal_issuer_sync_pending": (
                env._("Timbro is updating your issuer profile"),
                env._("Nothing to do now. Timbro finishes it by itself."),
                None,
            ),
            "fiscal_setup_unavailable": (
                env._("Timbro cannot read your invoicing setup right now"),
                env._("Nothing to do now. Check again in a few minutes."),
                None,
            ),
            "fiscal_binding_conflict": (
                env._("Timbro needs to review your business"),
                env._("Contact Timbro from the link."),
                HELP,
            ),
            "fiscal_issuer_rejected": (
                env._("Timbro needs to review your business"),
                env._("Contact Timbro from the link."),
                HELP,
            ),
            "capabilities_required": (
                env._("Turn on electronic invoicing in Timbro"),
                env._("Choose Invoices as a service for your business."),
                ONBOARDING,
            ),
        }
        title, hint, path = copy.get(
            code,
            (env._("Finish this step in Timbro"), env._("Open Timbro to see what is missing."), ""),
        )
        waiting = {"dgii": env._("Waiting for the DGII"), "timbro": env._("Waiting for Timbro")}
        return {
            "code": code,
            "title": title,
            "hint": hint,
            "details": [text for reason in reasons if (text := self._timbro_reason_text(reason))] + item["messages"],
            "types": (
                env._("Affects: %(types)s", types=", ".join(item["document_types"]))
                if item["document_types"]
                else False
            ),
            "waiting": waiting.get(item["owner"]),
            "url": None if path is None else f"{TIMBRO_WORKSPACE_URL}{path}",
        }

    def _timbro_reason_text(self, reason):
        env = self.env
        return {
            "signing_certificate_expired": env._("The certificate has expired."),
            "signing_certificate_not_yet_valid": env._("The certificate is not valid yet."),
            "authorization_missing": env._("No sequence is recorded for these types."),
            "range_exhausted": env._("The recorded sequence has no numbers left."),
            "authorization_expired": env._("The recorded sequence has expired."),
            "authorization_expiration_invalid": env._("The expiry date of the recorded sequence is invalid."),
            "authorization_range_overlap": env._("The recorded sequences overlap."),
            "sequence_rejected_by_dgii": env._("The DGII rejected the recorded sequence."),
            "authorization_not_active": env._("The DGII does not hold the sequence as active yet."),
            "authorization_not_observed": env._("The DGII's records do not show the sequence in effect yet."),
        }.get(reason)

    def _timbro_test_invoice_summary(self):
        self.ensure_one()
        result = self.timbro_test_invoice
        if not result:
            return False
        texts = {
            "processing": self.env._("Sent. The DGII has not answered yet."),
            "accepted": self.env._("Accepted by the DGII."),
            "rejected": self.env._("Rejected."),
            "action_required": self.env._("Timbro needs to review it."),
        }
        return {"status": result["status"], "text": texts[result["status"]], "detail": result.get("detail")}

    def _timbro_test_invoice_snapshot(self, reference):
        """One consumer sale, with the values of the E32 that the contract tests pin."""
        self.ensure_one()
        return {
            "source_id": reference,
            "source_version": "v1",
            "document_type": "32",
            "currency": "DOP",
            "amount_untaxed": "84.75",
            "amount_tax": "15.25",
            "amount_total": "100.00",
            "amount_non_billable": "0.00",
            "income_type": "01",
            "payment_type": "1",
            "lines": [
                {
                    "source_line_id": "1",
                    "description": self.env._("Timbro test invoice"),
                    "quantity": "1.00",
                    "unit_price": "100.0000",
                    "tax_treatment": "itbis_18",
                    "tax_included": True,
                    "measurement_unit": "43",
                    "item_kind": "service",
                }
            ],
        }

    def _timbro_record_test_invoice(self, projection, reference, request=None):
        normalized = normalize_projection(projection, request)
        status = TEST_INVOICE_STATUSES[normalized["status"]]
        detail = normalized["fiscal_number"] if status == "accepted" else normalized["diagnostic_message"]
        self._timbro_internal_write(
            {
                "timbro_test_invoice": {
                    "reference": reference,
                    "id": projection.get("id"),
                    "status": status,
                    "detail": detail,
                }
            }
        )

    def _timbro_refresh_test_invoice(self, client):
        """Ask Timbro again for the test invoice that the DGII had not answered."""
        self.ensure_one()
        result = self.timbro_test_invoice or {}
        if result.get("status") == "processing":
            self._timbro_record_test_invoice(client.invoices.retrieve(result["id"]), result["reference"])

    def _timbro_send_test_invoice(self, client):
        reference = f"odoo:{self._timbro_current_database_uuid()}:{self.id}:setup-test:{uuid.uuid4().hex}"
        request = build_issue_request(self._timbro_test_invoice_snapshot(reference))
        self._timbro_record_test_invoice(client.invoices.create(request), reference, request)

    def action_timbro_send_test_invoice(self):
        """Send one TesteCF E32 through the connected key, or look again for the one still waiting."""
        self.ensure_one()
        self._timbro_assert_administrator()
        if self.timbro_mode != "test":
            raise UserError(self.env._("Only an sk_test_ key sends test invoices. A live key issues real e-CF."))
        try:
            client = self._timbro_client()
            if (self.timbro_test_invoice or {}).get("status") == "processing":
                self._timbro_refresh_test_invoice(client)
            else:
                self._timbro_send_test_invoice(client)
        except TimbroError as error:
            if isinstance(error, AuthenticationError):
                self._timbro_mark_key_rejected()
            raise UserError(error_text(error, self.env)) from error
        summary = self._timbro_test_invoice_summary()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": self.env._("Test invoice"),
                "message": f"{summary['text']} {summary['detail'] or ''}".strip(),
                "type": {"accepted": "success", "processing": "info"}.get(summary["status"], "warning"),
                "sticky": summary["status"] in {"rejected", "action_required"},
                "next": {"type": "ir.actions.client", "tag": "soft_reload"},
            },
        }

    def _timbro_refresh_after_event(self, event):
        """Check the business again when an invoice answer may have changed what is missing."""
        self.ensure_one()
        invoice_id = event["data"]["id"]
        mine = (self.timbro_test_invoice or {}).get("id") == invoice_id
        recent = self.timbro_last_checked_at and fields.Datetime.now() - self.timbro_last_checked_at < (
            WEBHOOK_REFRESH_INTERVAL
        )
        if event["type"] in {"invoice.accepted", "invoice.rejected", "invoice.operatorRequired"} and (
            mine or not recent
        ):
            self._timbro_refresh_readiness()
