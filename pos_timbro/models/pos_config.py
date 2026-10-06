# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

ORDINARY_DOCUMENT_CODES = ("31", "32", "44", "45", "46")
CONSUMER_IDENTITY_THRESHOLD_DOP = 250000


class PosConfig(models.Model):
    _inherit = "pos.config"

    l10n_do_pos_fiscal_family = fields.Selection(
        selection_add=[("e", "E-series (e-CF)")],
        ondelete={"e": "set null"},
    )

    def _timbro_pos_route_is_e(self):
        self.ensure_one()
        session = self.current_session_id
        if session:
            return session.l10n_do_pos_fiscal_family == "e"
        return self.l10n_do_pos_fiscal_family == "e"

    @api.constrains("l10n_do_pos_fiscal_family", "company_id")
    def _check_timbro_anonymous_partner(self):
        for config in self.filtered(lambda record: record.l10n_do_pos_fiscal_family == "e"):
            if config.company_id.country_id.code != "DO":
                raise ValidationError(
                    self.env._("Timbro POS can only be enabled for a company in the Dominican Republic.")
                )
            if not config.company_id.l10n_do_final_consumer_partner_id:
                raise ValidationError(self.env._("Set up the anonymous final consumer before enabling Timbro."))

    @api.constrains("l10n_do_pos_fiscal_family", "set_tip_after_payment")
    def _check_timbro_tip_timing(self):
        if self.filtered(lambda config: config.l10n_do_pos_fiscal_family == "e" and config.set_tip_after_payment):
            raise ValidationError(self.env._("With Timbro enabled, the tip is recorded before payment."))

    def get_limited_partners_loading(self, offset=0):
        partner_ids = super().get_limited_partners_loading(offset)
        for config in self.filtered(lambda record: record._timbro_pos_route_is_e()):
            partner = config.company_id.l10n_do_final_consumer_partner_id
            if partner and (partner.id,) not in partner_ids:
                partner_ids.append((partner.id,))
        return partner_ids

    def _timbro_consumer_identity_threshold(self):
        self.ensure_one()
        dop = self.env.ref("base.DOP")
        return dop._convert(
            CONSUMER_IDENTITY_THRESHOLD_DOP,
            self.currency_id,
            self.company_id,
            fields.Date.context_today(self),
        )

    @api.constrains("l10n_do_pos_fiscal_family", "journal_id", "closing_journal_id", "company_id")
    def _check_timbro_sale_journals(self):
        configs = self.filtered(lambda config: config.l10n_do_pos_fiscal_family == "e")
        configs._timbro_validate_sale_journals()

    def _timbro_validate_sale_journals(self):
        self._check_company(["journal_id", "closing_journal_id"])
        for config in self:
            if not config.journal_id or config.journal_id.type != "sale":
                raise ValidationError(self.env._("Select a sales journal for invoices in the POS settings"))
            if not config.closing_journal_id or config.closing_journal_id.type != "sale":
                raise ValidationError(self.env._("Select a sales journal for session closing in the POS settings"))

    def check_timbro_sale_readiness(self, document_code, session_id=None):
        """Check a new collection; never call this to reconcile an existing payment."""
        self.ensure_one()
        self.check_access("read")
        if session_id:
            session = self.env["pos.session"].browse(session_id).exists()
            if len(session) != 1 or session.config_id != self:
                raise AccessError(self.env._("The selected POS session does not belong to this register."))
            session.check_access("read")
            route_is_e = session.l10n_do_pos_fiscal_family == "e"
        else:
            route_is_e = self._timbro_pos_route_is_e()
        if not route_is_e:
            return True
        if document_code not in ORDINARY_DOCUMENT_CODES:
            raise UserError(self.env._("This invoice type is unavailable at this register"))
        self._timbro_validate_sale_journals()
        # The caller's config access scopes this read to its company. No secrets are returned.
        company = self.company_id.sudo()
        blocker = company._timbro_connection_blocker()
        if blocker:
            raise UserError(blocker)
        if company._timbro_can_issue() and not company._timbro_can_issue(document_code):
            raise UserError(
                self.env._(
                    "Timbro cannot issue E%(code)s yet. Ask an accounting manager to finish its numbering in Timbro.",
                    code=document_code,
                )
            )
        if not company._timbro_can_issue():
            raise UserError(
                self.env._("Electronic invoicing is unavailable. Ask an accounting manager to review Timbro setup")
            )
        return True

    def _timbro_readiness_warning(self):
        self.ensure_one()
        if not self._timbro_pos_route_is_e() or self.company_id.sudo()._timbro_can_issue():
            return False
        return self.env._("You cannot issue invoices yet. Sales are recorded and their invoices stay pending.")

    @api.model
    def _load_pos_data_read(self, records, config):
        result = super()._load_pos_data_read(records, config)
        if result:
            values = result[0]
            values["l10n_do_pos_fiscal_family"] = config.l10n_do_pos_fiscal_family
            for name in [name for name in values if name.startswith("timbro_")]:
                del values[name]
            if config._timbro_pos_route_is_e():
                values["_timbro_consumer_identity_threshold"] = config._timbro_consumer_identity_threshold()
                values["_timbro_readiness_warning"] = config._timbro_readiness_warning()
        return result
