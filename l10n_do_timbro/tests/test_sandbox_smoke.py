import os
import time
from unittest import skipUnless
from unittest.mock import patch

from odoo import Command
from odoo.tests.common import TransactionCase, tagged

from .common import dominican_company

KEY = os.environ.get("TIMBRO_TEST_API_KEY")
RNC = os.environ.get("TIMBRO_TEST_RNC")
BASE_URL = os.environ.get("TIMBRO_BASE_URL")


@tagged("-standard", "external", "post_install", "-at_install")
@skipUnless(
    KEY and KEY.startswith("sk_test_") and RNC,
    "Set TIMBRO_TEST_API_KEY (sk_test_) and TIMBRO_TEST_RNC to issue in Timbro test mode",
)
class TimbroSandboxSmokeTests(TransactionCase):
    """Issue one real E32 in Timbro test mode (DGII TesteCF, no fiscal value)."""

    def test_sandbox_issues_a_consumer_invoice_with_its_files(self):
        self.env, company, journal, tax = dominican_company(self.env, vat=RNC)
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))
        if BASE_URL:
            self.enterContext(patch("odoo.addons.l10n_do_timbro.models.client.base_url", return_value=BASE_URL))
        company._timbro_connect(KEY)
        move = self.env["account.move"].create(
            {
                "move_type": "out_invoice",
                "journal_id": journal.id,
                "partner_id": company.timbro_final_consumer_partner_id.id,
                "invoice_line_ids": [Command.create({"name": "Café", "price_unit": 100, "tax_ids": tax.ids})],
            }
        )
        move.action_post()

        for _attempt in range(30):
            self.env["l10n_do_timbro.outbox"]._cron_drain()
            self.env.invalidate_all()
            if move.timbro_artifact_archive_status == "ready":
                break
            time.sleep(2)

        self.assertRegex(move.name, r"^E32\d{10}$")
        self.assertEqual(move.timbro_operation_status, "accepted")
        self.assertEqual(move.timbro_artifact_archive_status, "ready")
