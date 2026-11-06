# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from freezegun import freeze_time
from odoo.addons.l10n_do_timbro.tests.common import connect_timbro, dominican_company
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
@freeze_time("2026-11-20 16:00:00")
class TimbroBSeriesRefusalTests(TransactionCase):
    def test_only_a_connected_company_sends_a_refused_b_series_register_to_an_e_series_one(self):
        _env, company, _journal, _tax = dominican_company(self.env)
        # Without a date of its own, the company is past the DGII's general date.
        self.assertNotIn("Sell on an E-series register.", company._l10n_do_pos_b_series_refusal())
        connect_timbro(company)
        self.assertIn("Sell on an E-series register.", company._l10n_do_pos_b_series_refusal())
