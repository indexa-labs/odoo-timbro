# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.addons.l10n_do_timbro.models.client import base_url
from odoo.exceptions import UserError, ValidationError

from .checkout_client import payments_client


class ResCompany(models.Model):
    _inherit = "res.company"

    @api.constrains("timbro_final_consumer_partner_id")
    def _check_timbro_final_consumer_partner(self):
        for company in self:
            partner = company.timbro_final_consumer_partner_id
            if not partner and self.env["pos.config"].search_count(
                [("company_id", "=", company.id), ("l10n_do_pos_fiscal_family", "=", "e")]
            ):
                raise ValidationError(self.env._("La empresa necesita un consumidor final mientras use POS Timbro."))
            if partner and (partner.vat or (partner.company_id and partner.company_id != company)):
                raise ValidationError(
                    self.env._(
                        "El consumidor final debe pertenecer a la empresa y permanecer sin identificador fiscal."
                    )
                )

    @api.model
    def _load_pos_data_fields(self, config):
        return [*super()._load_pos_data_fields(config), "timbro_final_consumer_partner_id"]

    def _timbro_webhook_events(self):
        return [
            *super()._timbro_webhook_events(),
            "payment.succeeded",
            "payment.declined",
            "payment.canceled",
            "payment.expired",
        ]

    def _timbro_handle_webhook_event(self, event):
        result = super()._timbro_handle_webhook_event(event)
        if event["type"].startswith("payment."):
            # Registers waiting for this payment ask Checkout for its status at once.
            sessions = self.env["pos.session"].search([("company_id", "=", self.id), ("state", "!=", "closed")])
            for config in sessions.config_id:
                config._notify("TIMBRO_CHECKOUT_PAYMENT", {"id": event["data"]["id"]})
        return result

    def _timbro_payments_client(self):
        """A Payments client on the company's Timbro API key; use it as a context manager."""
        self.ensure_one()
        blocker = self._timbro_connection_blocker()
        if blocker:
            raise UserError(blocker)
        return payments_client(self._timbro_api_key(), base_url())
