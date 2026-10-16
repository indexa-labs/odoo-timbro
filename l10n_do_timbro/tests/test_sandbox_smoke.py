import os
import time
from pathlib import Path
from unittest import skipUnless
from unittest.mock import patch

from odoo import Command
from odoo.tests.common import TransactionCase, tagged

from .common import dominican_company

# An integration connected in test mode from another Odoo database: its client, key id, and private key file.
CLIENT_ID = os.environ.get("TIMBRO_TEST_CLIENT_ID")
KEY_ID = os.environ.get("TIMBRO_TEST_KEY_ID")
PRIVATE_KEY_FILE = os.environ.get("TIMBRO_TEST_PRIVATE_KEY_FILE")
RNC = os.environ.get("TIMBRO_TEST_RNC")
BASE_URL = os.environ.get("TIMBRO_BASE_URL")


@tagged("-standard", "external", "post_install", "-at_install")
@skipUnless(
    CLIENT_ID and KEY_ID and PRIVATE_KEY_FILE and RNC,
    "Set TIMBRO_TEST_CLIENT_ID, TIMBRO_TEST_KEY_ID, TIMBRO_TEST_PRIVATE_KEY_FILE, and TIMBRO_TEST_RNC to issue in "
    "Timbro test mode",
)
class TimbroSandboxSmokeTests(TransactionCase):
    """Issue one real E32 in Timbro test mode (DGII TesteCF, no fiscal value)."""

    def test_sandbox_issues_a_consumer_invoice_with_its_files(self):
        self.env, company, journal, tax = dominican_company(self.env, vat=RNC)
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        if BASE_URL:
            self.enterContext(patch("odoo.addons.timbro.models.client.base_url", return_value=BASE_URL))
        company._timbro_connect(CLIENT_ID, Path(PRIVATE_KEY_FILE).read_text(), KEY_ID)
        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": journal.id,
                "partner_id": company.l10n_do_final_consumer_partner_id.id,
                "invoice_line_ids": [Command.create({"name": "Café", "price_unit": 100, "tax_ids": tax.ids})],
            }
        )
        move.action_post()

        for _attempt in range(30):
            self.env["l10n_do_timbro.outbox"]._cron_drain()
            self.env.invalidate_all()
            if move.timbro_files_status == "ready":
                break
            time.sleep(2)

        self.assertRegex(move.name, r"^E32\d{10}$")
        self.assertEqual(move.timbro_invoice_status, "accepted")
        self.assertEqual(move.timbro_files_status, "ready")
