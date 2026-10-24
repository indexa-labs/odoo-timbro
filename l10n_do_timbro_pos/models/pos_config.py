# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging

from odoo import api, fields, models
from odoo.addons.l10n_do_timbro.models.client import APPLICATION
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)
ORDINARY_DOCUMENT_CODES = ("31", "32", "44", "45", "46")
RETURN_DOCUMENT_CODE = "34"


class PosConfig(models.Model):
    _inherit = "pos.config"

    l10n_do_pos_fiscal_family = fields.Selection(
        selection_add=[("e", "E-series (e-CF)")],
        ondelete={"e": "set null"},
    )

    @api.model
    def _l10n_do_pos_default_fiscal_family(self, company):
        family = super()._l10n_do_pos_default_fiscal_family(company)
        return "e" if family and company.sudo().timbro_connection_state == "connected" else family

    def _timbro_move_to_e_series(self):
        """Give B-series registers that never sold on B the E series, as a register created after connecting gets.

        An open session or a saved B sale means the business numbers that register with its own B authorizations.
        A register whose settings the E series refuses keeps B, so the connection never fails because of it.
        """
        groups = (
            self.env["pos.order"]
            .sudo()
            ._read_group([("config_id", "in", self.ids), ("l10n_do_pos_fiscal_family", "=", "b")], ["config_id"])
        )
        sold_on_b = self.browse([config.id for [config] in groups])
        for config in self - sold_on_b:
            if config.current_session_id:
                continue
            try:
                with self.env.cr.savepoint():
                    config.l10n_do_pos_fiscal_family = "e"
            except (UserError, ValidationError) as error:
                _logger.warning("Register %s keeps fiscal series B: %s", config.display_name, error)

    def _timbro_pos_is_e_series(self):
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
                    self.env._(
                        "Timbro can only be enabled in the point of sale of a company in the Dominican Republic."
                    )
                )
            if not config.company_id.l10n_do_final_consumer_partner_id:
                raise ValidationError(self.env._("Set up the anonymous final consumer before enabling Timbro."))

    @api.constrains("l10n_do_pos_fiscal_family", "journal_id", "closing_journal_id", "company_id")
    def _check_timbro_sale_journals(self):
        configs = self.filtered(lambda config: config.l10n_do_pos_fiscal_family == "e")
        configs._timbro_validate_sale_journals()

    def _timbro_validate_sale_journals(self):
        self._check_company(["journal_id", "closing_journal_id"])
        for config in self:
            if not config.journal_id or config.journal_id.type != "sale":
                raise ValidationError(self.env._("Select a sales journal for invoices in the POS settings."))
            if not config.closing_journal_id or config.closing_journal_id.type != "sale":
                raise ValidationError(self.env._("Select a sales journal for session closing in the POS settings."))

    def _timbro_readiness_warning(self):
        self.ensure_one()
        if not self._timbro_pos_is_e_series():
            return False
        company = self.company_id.sudo()
        if not company._timbro_can_issue() or company._timbro_connection_blocker(APPLICATION):
            return self.env._("You cannot issue invoices yet. Sales are recorded and their invoices stay pending.")
        DocumentType = self.env["l10n_latam.document.type"].sudo()
        unready = DocumentType.union(
            DocumentType._timbro_for_code(code)
            for code in (*ORDINARY_DOCUMENT_CODES, RETURN_DOCUMENT_CODE)
            if not company._timbro_can_issue(code)
        )
        if not unready:
            return False
        return self.env._(
            "You cannot issue these invoice types yet: %(documents)s. "
            "Sales that use them are recorded and their invoices stay pending.",
            documents=", ".join(unready.mapped("name")),
        )

    @api.model
    def _load_pos_data_read(self, records, config):
        result = super()._load_pos_data_read(records, config)
        if result:
            values = result[0]
            values["l10n_do_pos_fiscal_family"] = config.l10n_do_pos_fiscal_family
            for name in [name for name in values if name.startswith("timbro_")]:
                del values[name]
            if config._timbro_pos_is_e_series():
                values["_timbro_readiness_warning"] = config._timbro_readiness_warning()
        return result
