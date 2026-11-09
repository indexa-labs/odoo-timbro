from unittest.mock import patch

from odoo.tests.common import TransactionCase, tagged
from stdnum.do import rnc

from .common import FakeTimbro, connect_timbro, refusal, routed_to, timbro_company


class UnavailableTimbro(FakeTimbro):
    """Refuses every business read with 503 while `down`, as Timbro does when it cannot answer."""

    down = True

    def __call__(self, request):
        if request.url.path == "/v1/business" and self.down:
            return refusal(503, "service_unavailable")
        return super().__call__(request)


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

    def test_a_business_timbro_cannot_answer_does_not_hold_back_the_others(self):
        # Neither was tried yet, so the first run takes the one created first, while Timbro is down.
        failing, healthy = (
            timbro_company(self.env, name=name, vat=vat)[1]
            for name, vat in (("Negocio que falla", "101850043"), ("Negocio sano", "131793916"))
        )
        connect_timbro(failing)
        connect_timbro(healthy)

        Cron = type(self.env["ir.cron"])
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        # Each run has time for one business, the way a slow answer uses up a real run.
        self.enterContext(
            patch.object(Cron, "_commit_progress", lambda self, processed=0, **kwargs: 0 if processed else 1)
        )
        with routed_to(UnavailableTimbro()) as timbro:
            self.env["timbro.integration"]._cron_refresh_readiness()
            timbro.down = False
            self.env["timbro.integration"]._cron_refresh_readiness()

        self.assertTrue(healthy._timbro_integration().last_checked_at)
        self.assertFalse(failing._timbro_integration().last_checked_at)
