from datetime import datetime

import httpx
from odoo.tests.common import TransactionCase, tagged

from ..models.timbro_integration import DOMINICAN_TIME
from .common import FakeTimbro, connect_timbro, refusal, routed_to, timbro_company


class FakeRates(FakeTimbro):
    """Answers `GET /v1/exchange-rates/{currency}` with a rate as the staging Gateway returns it."""

    def __init__(self, rates):
        super().__init__()
        self.rates = rates
        self.requested = []

    def __call__(self, request):
        prefix = "/v1/exchange-rates/"
        if request.method == "GET" and request.url.path.startswith(prefix):
            currency = request.url.path.removeprefix(prefix)
            self.requested.append((currency, request.url.params.get("date")))
            if currency not in self.rates:
                return refusal(404, "exchange_rate_not_found")
            return httpx.Response(
                200,
                json={
                    "object": "exchange_rate_observation",
                    "currency": currency,
                    "rate": self.rates[currency],
                    "rateDate": "2026-10-15",
                    "source": "dgii",
                },
            )
        return super().__call__(request)


@tagged("post_install", "-at_install")
class TimbroExchangeRateTests(TransactionCase):
    def setUp(self):
        super().setUp()
        self.env, self.company = timbro_company(self.env)
        connect_timbro(self.company)
        self.today = datetime.now(DOMINICAN_TIME).date()
        self.usd, self.eur = self.env.ref("base.USD"), self.env.ref("base.EUR")
        (self.usd | self.eur).active = True

    def _rates(self):
        rates = self.env["res.currency.rate"].search([("company_id", "=", self.company.id), ("name", "=", self.today)])
        return {rate.currency_id.name: round(rate.inverse_company_rate, 4) for rate in rates}

    def test_the_cron_records_todays_dgii_rate_in_pesos_once(self):
        with routed_to(FakeRates({"USD": "61.1477", "EUR": "68.4549"})) as timbro:
            self.env["timbro.integration"]._cron_import_exchange_rates()
            self.env["timbro.integration"]._cron_import_exchange_rates()

        self.assertEqual(self._rates(), {"USD": 61.1477, "EUR": 68.4549})
        self.assertEqual(self.usd.with_company(self.company).inverse_rate, 61.1477)
        self.assertCountEqual(timbro.requested, [("USD", self.today.isoformat()), ("EUR", self.today.isoformat())])

    def test_a_rate_entered_for_today_is_kept_and_a_missing_rate_is_retried_later(self):
        self.env["res.currency.rate"].create(
            {"currency_id": self.usd.id, "company_id": self.company.id, "name": self.today, "inverse_company_rate": 60}
        )
        with routed_to(FakeRates({"USD": "61.1477"})):
            self.env["timbro.integration"]._cron_import_exchange_rates()
        self.assertEqual(self._rates(), {"USD": 60})

        with routed_to(FakeRates({"EUR": "68.4549"})):
            self.env["timbro.integration"]._cron_import_exchange_rates()
        self.assertEqual(self._rates(), {"USD": 60, "EUR": 68.4549})

    def test_only_active_currencies_are_imported_and_a_copied_database_imports_none(self):
        self.eur.active = False
        self.company._timbro_integration().database_uuid = "another-database"
        with routed_to(FakeRates({"USD": "61.1477", "EUR": "68.4549"})) as timbro:
            self.env["timbro.integration"]._cron_import_exchange_rates()
        self.assertFalse(timbro.requested)

        self.company._timbro_integration().database_uuid = self.env["timbro.integration"]._current_database_uuid()
        with routed_to(FakeRates({"USD": "61.1477", "EUR": "68.4549"})) as timbro:
            self.env["timbro.integration"]._cron_import_exchange_rates()
        self.assertEqual(timbro.requested, [("USD", self.today.isoformat())])
