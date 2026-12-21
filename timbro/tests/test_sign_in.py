from datetime import timedelta
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.modules.neutralize import get_installed_modules, get_neutralization_queries
from odoo.tests import new_test_user
from odoo.tests.common import HttpCase, TransactionCase, tagged

from ..wizards.timbro_sign_in import SETTINGS_PATH
from .common import (
    CLIENT_ID,
    ISSUER,
    ISSUER_TAX_ID,
    business,
    connect_signed_in,
    fake_timbro,
    sign_in,
    timbro_company,
)

OTHER_RNC = "101010101"


@tagged("post_install", "-at_install")
class TimbroSignInTests(TransactionCase):
    def setUp(self):
        super().setUp()
        self.env, self.company = timbro_company(self.env)
        self.timbro = self.enterContext(fake_timbro())
        # Which events Timbro delivers depends on the add-ons installed; these tests pin none.
        self.enterContext(patch.object(self.registry["res.company"], "_timbro_webhook_events", lambda self: []))

    def test_signing_in_connects_the_company_with_a_key_that_stays_in_odoo(self):
        integration = sign_in(self.company, self.timbro)

        self.assertRecordValues(integration, [{"mode": "test", "state": "connected"}])
        [client_id] = set(self.timbro.clients) - {CLIENT_ID}
        registered = self.timbro.clients[client_id]["metadata"]
        self.assertEqual(integration.client_id, client_id)
        self.assertEqual(registered["token_endpoint_auth_method"], "private_key_jwt")
        self.assertEqual(registered["resources"], [f"{ISSUER}/v1"])
        self.assertEqual([key["kid"] for key in registered["jwks"]["keys"]], [integration.key_id])
        self.assertNotIn("d", registered["jwks"]["keys"][0], "only the public key leaves Odoo")
        self.assertEqual(self.company.timbro_setup_heading, "Connected to Timbro in test mode")
        self.assertFalse(self.env["timbro.sign.in"].search([]), "a finished sign-in is forgotten")

        self.company._timbro_admin_client().business.retrieve()
        self.assertRegex(self.timbro.business_reads[-1], r"^Bearer machine_token_\d+$")

        accountant = new_test_user(self.env, login="timbro-accountant", groups="account.group_account_manager")
        accountant.company_ids |= self.company
        with self.assertRaises(AccessError):
            integration.with_user(accountant).with_context(allowed_company_ids=self.company.ids).read(["private_key"])

    def test_a_callback_odoo_did_not_start_or_from_another_issuer_connects_nothing(self):
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "https://erp.example.com")
        action = self.env["timbro.sign.in"]._start(self.company)
        query = {name: value[0] for name, value in parse_qs(urlsplit(self.timbro.approve(action["url"])).query).items()}
        SignIn = self.env["timbro.sign.in"]

        with self.assertRaisesRegex(UserError, "expired"):
            SignIn._from_state("forged")._complete_authorization(code=query["code"], issuer=ISSUER, error=None)
        with self.assertRaisesRegex(UserError, "did not come from Timbro"):
            SignIn._from_state(query["state"])._complete_authorization(
                code=query["code"], issuer="https://attacker.example", error=None
            )
        with self.assertRaisesRegex(UserError, "did not approve"):
            SignIn._from_state(query["state"])._complete_authorization(code=None, issuer=None, error="access_denied")
        self.assertFalse(self.company._timbro_integration())

    def test_a_sign_in_returns_only_to_a_path_on_this_odoo(self):
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "https://erp.example.com")
        SignIn = self.env["timbro.sign.in"]
        for path in (
            "https://attacker.example/odoo",
            "//attacker.example",
            "/\\attacker.example",
            "odoo",
            # Browsers drop tabs and newlines from a link, which would leave "//attacker.example".
            "/\t/attacker.example",
            "/\n/attacker.example",
            "/odoo\\..\\attacker.example",
        ):
            with self.subTest(path), self.assertRaises(ValueError):
                SignIn._start(self.company, return_path=path)
        self.assertFalse(SignIn.search([]))

        SignIn._start(self.company)
        self.assertEqual(SignIn.search([]).return_path, SETTINGS_PATH)

    def test_without_an_https_address_odoo_asks_for_one_before_signing_in(self):
        for base_url in ("http://odoo.lan:8069", "http://localhost:8069"):
            with self.subTest(base_url):
                self.env["ir.config_parameter"].sudo().set_str("web.base.url", base_url)
                with self.assertRaisesRegex(UserError, "Sign in to Odoo at its HTTPS address"):
                    self.env["timbro.sign.in"]._start(self.company)
        self.assertFalse(self.env["timbro.sign.in"].search([]))

    def test_the_sign_in_names_the_company_rnc_and_a_company_without_one_takes_its_business_rnc(self):
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "https://erp.example.com")
        action = self.env["timbro.sign.in"]._start(self.company)
        self.assertEqual(parse_qs(urlsplit(action["url"]).query)["rnc"], [ISSUER_TAX_ID])

        _env, unnamed = timbro_company(self.env, name="Empresa sin RNC", vat=False)
        self.timbro.businesses[OTHER_RNC] = business(rnc=OTHER_RNC)
        action = self.env["timbro.sign.in"]._start(unnamed)
        self.assertNotIn("rnc", parse_qs(urlsplit(action["url"]).query))
        sign_in(unnamed, self.timbro, rnc=OTHER_RNC)
        self.assertEqual(unnamed.vat, OTHER_RNC)

    def test_a_business_with_another_rnc_connects_nothing(self):
        # A Timbro that predates the RNC in the sign-in could still approve another business.
        self.timbro.business = business(rnc=OTHER_RNC)
        with self.assertRaisesRegex(UserError, "RNC 101010101.*Settings › Integrations"):
            sign_in(self.company, self.timbro)
        self.assertFalse(self.company._timbro_integration())

    def test_settings_connect_each_other_company_to_its_own_business_and_link_to_it(self):
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "https://erp.example.com")
        _env, conex = timbro_company(self.env, name="Conex", vat=OTHER_RNC)
        self.timbro.businesses[OTHER_RNC] = business(rnc=OTHER_RNC)
        settings = self.env["res.config.settings"].create({})
        self.assertEqual(settings.company_id, self.company)
        self.assertIn(conex, settings.timbro_other_company_ids)
        self.assertNotIn(self.company, settings.timbro_other_company_ids)

        action = conex.action_timbro_connect()
        self.assertEqual(parse_qs(urlsplit(action["url"]).query)["rnc"], [OTHER_RNC])
        sign_in(conex, self.timbro)
        self.assertEqual(conex.timbro_setup_state, "connected")
        self.assertFalse(self.company._timbro_integration())
        # Live mode needs a second approval in Portal Timbro, whose link opens Conex's business.
        with self.assertRaisesRegex(UserError, r"/settings/business\?tab=connections&rnc=101010101"):
            conex._timbro_switch_to_live()

    def test_settings_buttons_act_on_the_company_and_reload_the_page(self):
        connect_signed_in(self.company)
        settings = self.env["res.config.settings"].create({})
        portal = settings.action_timbro_open_workspace()
        self.assertEqual(portal, self.company.action_timbro_open_workspace())
        self.assertEqual((portal["url"], portal["target"]), (f"https://app.timbro.do/?rnc={ISSUER_TAX_ID}", "new"))

        soft_reload = {"type": "ir.actions.client", "tag": "soft_reload"}
        self.assertEqual(self.company.action_timbro_refresh_readiness()["params"]["next"], soft_reload)
        self.assertEqual(settings.action_timbro_switch_to_live()["params"]["next"], soft_reload)
        self.assertEqual(self.company._timbro_integration().mode, "live")

    def test_a_disconnected_or_copied_integration_forgets_its_client_and_key(self):
        sign_in(self.company, self.timbro)
        self.company._timbro_disconnect()
        self.assertFalse(self.env["timbro.integration"].sudo().search([]))

        sign_in(self.company, self.timbro)
        self.env["timbro.sign.in"]._start(self.company)
        for query in get_neutralization_queries(get_installed_modules(self.env.cr)):
            if "timbro_" in query:
                self.env.cr.execute(query)
        self.env.invalidate_all()
        self.assertFalse(self.env["timbro.integration"].sudo().search([]))
        self.assertFalse(self.env["timbro.sign.in"].sudo().search([]))
        self.assertEqual(self.company.timbro_setup_state, "not_connected")


@tagged("post_install", "-at_install")
class TimbroSignInCallbackTests(HttpCase):
    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_timbro())
        self.enterContext(patch.object(self.registry["res.company"], "_timbro_webhook_events", lambda self: []))
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "https://erp.example.com")
        self.admin = self.env.ref("base.user_admin")
        _env, company = timbro_company(self.env)
        self.admin.company_ids |= company
        self.company = company.with_user(self.admin)
        self.authenticate("admin", "admin")

    def _callback(self, return_path=SETTINGS_PATH, error=None, expired=False):
        """Start a sign-in as the administrator, and open the callback Timbro sends them back to."""
        SignIn = self.env["timbro.sign.in"].with_user(self.admin)
        action = SignIn._start(self.company, return_path=return_path)
        if expired:
            SignIn.search([], order="id desc", limit=1).sudo().expires_at = fields.Datetime.now() - timedelta(seconds=1)
        callback = urlsplit(self.timbro.approve(action["url"]))
        query = f"{callback.query}&error={error}" if error else callback.query
        response = self.url_open(f"{callback.path}?{query}", allow_redirects=False)
        self.env.invalidate_all()
        return response

    def test_a_sign_in_from_settings_returns_to_settings(self):
        response = self._callback()
        self.assertEqual((response.status_code, response.headers["Location"]), (303, SETTINGS_PATH))
        self.assertEqual(self.company.timbro_setup_state, "connected")

    def test_a_sign_in_returns_to_the_page_that_started_it_even_when_it_fails(self):
        declined = self._callback("/odoo/action-timbro-page", error="access_denied")
        self.assertIn("You did not approve the connection in Timbro.", declined.text)
        self.assertIn('href="/odoo/action-timbro-page"', declined.text)
        # Approving in Timbro can outlast the sign-in, which still knows its way back.
        expired = self._callback("/odoo/action-timbro-page", expired=True)
        self.assertIn("This sign-in expired", expired.text)
        self.assertIn('href="/odoo/action-timbro-page"', expired.text)
        self.assertFalse(self.company._timbro_integration())

        approved = self._callback("/odoo/action-timbro-page")
        self.assertEqual(approved.headers["Location"], "/odoo/action-timbro-page")
        self.assertEqual(self.company.timbro_setup_state, "connected")

    def test_a_callback_odoo_did_not_start_shows_why_and_the_way_back(self):
        response = self.url_open("/timbro/oauth/callback?code=stolen&state=forged&iss=https://api.timbro.do")
        self.assertEqual(response.status_code, 200)
        self.assertIn("We could not connect to Timbro", response.text)
        self.assertIn("This sign-in expired", response.text)
        self.assertIn('href="/odoo/action-account.action_account_config"', response.text)
