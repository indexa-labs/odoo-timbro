# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo.addons.timbro.tests.common import timbro_company
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class TimbroPaymentTransactionTests(TransactionCase):
    def test_a_payer_sees_why_a_company_without_timbro_cannot_collect(self):
        env, company = timbro_company(self.env)
        provider = env.ref("payment_timbro.payment_provider_timbro").copy(
            {"company_id": company.id, "is_published": True, "is_live": False, "active": True}
        )
        tx = env["payment.transaction"].create(
            {
                "provider_id": provider.id,
                "payment_method_id": env.ref("payment_timbro.payment_method_card").id,
                "amount": 100,
                "currency_id": company.currency_id.id,
                "partner_id": company.partner_id.id,
                "reference": "TEST-TIMBRO-NO-CONNECTION",
                "operation": "online_redirect",
            }
        )
        blocker = company._timbro_connection_blocker()
        self.assertTrue(blocker)

        self.assertEqual(tx._get_processing_values()["state"], "error")
        self.assertEqual(tx.state_message, blocker)
