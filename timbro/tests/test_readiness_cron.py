from unittest.mock import patch

from odoo.tests.common import TransactionCase, tagged
from stdnum.do import rnc

from .common import FakeTimbro, connect_timbro, routed_to, timbro_company


@tagged("post_install", "-at_install")
class TimbroReadinessCronTests(TransactionCase):
    def test_every_connected_business_is_read_again(self):
        companies = []
        for index in range(55):
            _env, company = timbro_company(
                self.env, name=f"Negocio {index}", vat=f"1{index:07d}" + rnc.calc_check_digit(f"1{index:07d}")
            )
            connect_timbro(company)
            companies.append(company)
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))

        with routed_to(FakeTimbro()) as timbro:
            self.env["timbro.integration"]._cron_refresh_readiness()

        self.assertEqual(len(timbro.business_reads), 55)
        self.assertTrue(all(company._timbro_integration().last_checked_at for company in companies))
