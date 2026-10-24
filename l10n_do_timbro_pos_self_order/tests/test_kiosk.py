"""A self-order kiosk on an E-series register."""

from unittest.mock import patch

from odoo.addons.l10n_do_pos_self_order.tests.common import KioskCommon
from odoo.addons.l10n_do_timbro.tests.common import fake_timbro
from odoo.addons.l10n_do_timbro_pos.tests.common import TimbroPosTourCommon
from odoo.tests import tagged


@tagged("post_install", "-at_install")
class TimbroKioskTests(KioskCommon, TimbroPosTourCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.kiosk = cls._create_timbro_config("Quiosco Timbro", "TKSK")
        cls._make_kiosk(cls.kiosk)

    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))

    def test_a_kiosk_sale_is_issued_as_an_e32_and_its_ticket_prints_it(self):
        good = self.env["product.product"].search([("name", "=", "Timbro POS good")])
        response = self.kiosk_order(self.kiosk, good)
        order = self.env["pos.order"].browse(response["result"]["pos.order"][0]["id"])

        self.pay_at_kiosk(order, self.kiosk.payment_method_ids.filtered(lambda method: method.type == "cash"))

        self.assertEqual(order.l10n_do_document_code, "32")
        self.assertEqual(order.account_move.partner_id, self.anonymous)
        self.env["l10n_do_timbro.outbox"]._cron_drain()
        self.env.invalidate_all()
        self.assertEqual(
            [(request["type"], request["expectedTotals"]["total"]) for request in self.timbro.created],
            [("E32", "118.00")],
        )
        printed = order._load_pos_self_data_read(order, self.kiosk)[0]
        self.assertEqual(printed["timbro_fiscal_state"], "fiscal_issued")
        self.assertEqual(printed["timbro_receipt_identity"]["number"], "E320000000001")
