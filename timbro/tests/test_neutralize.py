from odoo.modules.neutralize import get_installed_modules, get_neutralization_queries
from odoo.tests.common import TransactionCase, tagged

from .common import connect_timbro, timbro_company


@tagged("post_install", "-at_install")
class TimbroNeutralizeTests(TransactionCase):
    def test_a_copied_database_forgets_every_integration(self):
        _env, first = timbro_company(self.env, name="Colmado uno")
        _env, second = timbro_company(self.env, name="Colmado dos", vat="101010101")
        for company in first | second:
            connect_timbro(company, webhook_endpoint_id="we_1", webhook_secret="whsec_x", webhook_token="token")
        self.assertEqual(first.timbro_connection_state, "connected")

        for query in get_neutralization_queries(get_installed_modules(self.env.cr)):
            if "timbro_integration" in query:
                self.env.cr.execute(query)
        self.env.invalidate_all()

        self.assertFalse(self.env["timbro.integration"].sudo().search([]))
        self.assertEqual((first | second).mapped("timbro_connection_state"), ["not_connected", "not_connected"])
