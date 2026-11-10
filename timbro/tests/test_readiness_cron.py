from datetime import datetime, timedelta
from unittest.mock import patch

from freezegun import freeze_time
from odoo import fields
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

    def test_a_cycle_ends_once_every_business_was_tried(self):
        for name, vat in (("Negocio uno", "101850043"), ("Negocio dos", "131793916")):
            connect_timbro(timbro_company(self.env, name=name, vat=vat)[1])
        progress = {}

        def commit_progress(cron, processed=0, *, remaining=None):
            progress["remaining"] = max(progress["remaining"] - processed, 0) if remaining is None else remaining
            # Each run has time for one business.
            return 0 if processed else 1

        Cron = type(self.env["ir.cron"])
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        self.enterContext(patch.object(Cron, "_commit_progress", commit_progress))
        Integration = self.env["timbro.integration"]
        with routed_to(FakeTimbro()) as timbro:
            Integration._cron_refresh_readiness()
            Integration._cron_refresh_readiness()
            self.assertEqual((progress["remaining"], len(timbro.business_reads)), (0, 2))

            # Both were tried before the cycle started, so it reads each of them once.
            Integration.search([]).readiness_attempted_at = fields.Datetime.now() - timedelta(hours=1)
            Integration._cron_refresh_readiness()
            Integration._cron_refresh_readiness()
            self.assertEqual((progress["remaining"], len(timbro.business_reads)), (0, 4))

    def test_a_business_tried_during_a_run_is_read_at_the_next_interval(self):
        for name, vat in (("Negocio uno", "101850043"), ("Negocio dos", "131793916")):
            connect_timbro(timbro_company(self.env, name=name, vat=vat)[1])
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        started = datetime(2026, 11, 10, 12, 0, 0)
        Integration = self.env["timbro.integration"]
        with routed_to(FakeTimbro()) as timbro:
            # Odoo records lastcall as the moment a run started, before it tried any business.
            with freeze_time(started + timedelta(seconds=5)):
                Integration.with_context(lastcall=started - timedelta(minutes=30))._cron_refresh_readiness()
            with freeze_time(started + timedelta(minutes=30)):
                Integration.with_context(lastcall=started)._cron_refresh_readiness()

        self.assertEqual(len(timbro.business_reads), 4)
