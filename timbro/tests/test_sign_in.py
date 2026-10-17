from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.modules.neutralize import get_installed_modules, get_neutralization_queries
from odoo.tests import new_test_user
from odoo.tests.common import HttpCase, TransactionCase, tagged

from .common import CLIENT_ID, CONNECT_TOKEN, ISSUER, business, fake_timbro, sign_in, timbro_company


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

        self.company._timbro_client().business.retrieve()
        self.assertRegex(self.timbro.business_reads[-1], r"^Bearer machine_token_\d+$")

        accountant = new_test_user(self.env, login="timbro-accountant", groups="account.group_account_manager")
        accountant.company_ids |= self.company
        with self.assertRaises(AccessError):
            integration.with_user(accountant).with_context(allowed_company_ids=self.company.ids).read(["private_key"])

    def test_a_database_timbro_creates_connects_with_the_approval_given_in_portal(self):
        self.company.vat = False
        integration = self.env["timbro.sign.in"]._connect_approved_company(self.company, CONNECT_TOKEN)

        self.assertRecordValues(integration, [{"mode": "test", "state": "connected"}])
        self.assertEqual(self.company.vat, "131793916")

    def test_without_a_callback_address_odoo_waits_for_the_approval_in_timbro(self):
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "http://odoo.lan:8069")
        action = self.env["timbro.sign.in"]._start(self.company)
        device = self.env["timbro.sign.in"].browse(action["res_id"])
        self.assertRecordValues(
            device,
            [
                {
                    "flow": "device",
                    "user_code": "ATXESQXK",
                    "verification_url": "https://app.timbro.do/oauth/device?user_code=ATXESQXK",
                    "interval": 5,
                }
            ],
        )

        self.assertEqual(device.poll_approval(), {"status": "pending", "interval": 5})
        self.timbro.device_error = "slow_down"
        self.assertEqual(device.poll_approval(), {"status": "pending", "interval": 10})
        self.timbro.device_error = "authorization_pending"
        self.assertEqual(device.poll_approval(), {"status": "pending", "interval": 10}, "a slow_down lasts")
        self.timbro.device_error = None
        outcome = device.poll_approval()

        self.assertEqual(outcome["status"], "connected")
        self.assertEqual(outcome["action"]["params"]["message"], "Connected to Timbro in test mode")
        self.assertEqual(self.company.timbro_setup_state, "connected")
        self.assertFalse(device.exists(), "a finished sign-in is forgotten")

    def test_a_declined_or_expired_device_code_connects_nothing(self):
        self.env["ir.config_parameter"].sudo().set_str("web.base.url", "http://odoo.lan:8069")
        SignIn = self.env["timbro.sign.in"]

        self.timbro.device_error = "access_denied"
        declined = SignIn.browse(SignIn._start(self.company)["res_id"]).poll_approval()
        self.timbro.device_error = "expired_token"
        expired = SignIn.browse(SignIn._start(self.company)["res_id"]).poll_approval()
        self.timbro.device_error = None
        late = SignIn.browse(SignIn._start(self.company)["res_id"])
        late.expires_at = fields.Datetime.now()

        self.assertRegex(declined["message"], "declined")
        self.assertEqual((declined["status"], expired["status"]), ("declined", "expired"))
        self.assertEqual(late.poll_approval(), expired, "Odoo stops asking once the code expired")
        self.assertFalse(self.company._timbro_integration())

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

    def test_approving_another_business_connects_nothing(self):
        self.timbro.business = business(rnc="101010101")
        with self.assertRaisesRegex(UserError, "RNC 101010101.*Settings › Connections"):
            sign_in(self.company, self.timbro)
        self.assertFalse(self.company._timbro_integration())

    def test_live_mode_starts_once_timbro_approves_it(self):
        integration = sign_in(self.company, self.timbro)
        with self.assertRaisesRegex(UserError, "has not approved live mode"):
            self.company._timbro_switch_to_live()
        self.assertEqual(integration.mode, "test")

        self.timbro.grant_live()
        self.company._timbro_switch_to_live()

        self.assertEqual(integration.mode, "live")
        self.assertEqual(self.company.timbro_setup_heading, "Connected to Timbro in live mode")
        self.assertIn("sequences:live", list(self.timbro.access_tokens.values())[-1][1])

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
    def test_a_callback_odoo_did_not_start_shows_why_and_the_way_back(self):
        self.authenticate("admin", "admin")
        response = self.url_open("/timbro/oauth/callback?code=stolen&state=forged&iss=https://api.timbro.do")
        self.assertEqual(response.status_code, 200)
        self.assertIn("This sign-in expired", response.text)
        self.assertIn('href="/odoo/action-account.action_account_config"', response.text)
