"""The Odoo Apps Store refuses an add-on name it cannot list, which unpublishes every module of the repository."""

import ast
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
ADDONS = sorted(path.parent.name for path in ROOT.glob("*/__manifest__.py"))


class AppsStoreTests(unittest.TestCase):
    def test_names_fit_the_store(self):
        for addon in ADDONS:
            name = ast.literal_eval((ROOT / addon / "__manifest__.py").read_text())["name"]
            with self.subTest(addon=addon):
                self.assertLessEqual(len(name), 25, name)
                self.assertNotRegex(name.lower(), r"indexa|odoo")
                self.assertTrue(name.isascii())


if __name__ == "__main__":
    unittest.main()
