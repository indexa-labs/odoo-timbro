import os
from unittest.mock import patch

from odoo.tests.common import TransactionCase, tagged
from odoo.tools import config

from ..models.client import DEFAULT_API_ORIGIN, api_origin


@tagged("post_install", "-at_install")
class TimbroApiOriginTests(TransactionCase):
    def test_the_environment_wins_over_the_configuration_file(self):
        without_origin = {name: value for name, value in os.environ.items() if name != "ODOO_TIMBRO_BASE_URL"}
        with patch.dict(os.environ, without_origin, clear=True), patch.object(config, "options", {}):
            self.assertEqual(api_origin(), DEFAULT_API_ORIGIN)

            config.options["timbro_base_url"] = "https://api.timbro.dev"
            self.assertEqual(api_origin(), "https://api.timbro.dev")

            os.environ["ODOO_TIMBRO_BASE_URL"] = "https://staging.example.do"
            self.assertEqual(api_origin(), "https://staging.example.do")
