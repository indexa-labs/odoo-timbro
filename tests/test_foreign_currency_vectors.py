"""The foreign currency arithmetic vectors shared with Timbro and Checkout."""

import hashlib
import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "l10n_do_timbro"))
from mapping.totals import currency_fiscal_totals  # noqa: E402
from mapping.values import BILLING_INDICATORS  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "currency-vectors.json"
TIMBRO_CURRENCY_VECTORS_SHA256 = "557c6a4f28ace31a3a1612d75685bff3291e441999c8101f23b25b0ab8f71fbc"


def mapped_lines(lines):
    return [
        {
            "quantity": line["quantity"],
            "unit_price": line["unitPrice"],
            "billing_indicator": BILLING_INDICATORS[line["tax"]["kind"]],
            "tax_included": line["tax"].get("included", False),
            "additional_tax_codes": ["001"] if line.get("legalTip") else [],
        }
        for line in lines
    ]


def assert_totals(test, actual, expected):
    test.assertEqual(actual.base, Decimal(expected["montoGravadoTotal"]) + Decimal(expected["exempt"] or "0"))
    test.assertEqual(actual.tax, Decimal(expected["totalItbis"]))
    test.assertEqual(actual.total, Decimal(expected["montoTotal"]))


class ForeignCurrencyVectorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.document = json.loads(FIXTURE.read_text())
        cls.vectors = cls.document["vectors"]

    def test_the_complete_fixture_is_byte_identical_to_timbro(self):
        self.assertEqual(hashlib.sha256(FIXTURE.read_bytes()).hexdigest(), TIMBRO_CURRENCY_VECTORS_SHA256)
        self.assertEqual(len(self.vectors), self.document["count"])

    def test_document_vectors_match_the_mapper_group_calculation_in_both_currencies(self):
        for vector in self.vectors:
            if vector["kind"] != "document":
                continue
            with self.subTest(vector=vector["id"]):
                totals = currency_fiscal_totals(
                    mapped_lines(vector["input"]["lines"]), Decimal(vector["input"]["exchangeRate"])
                )
                assert_totals(self, totals.pricing, vector["expected"]["foreign"])
                assert_totals(self, totals.fiscal, vector["expected"]["dop"])


if __name__ == "__main__":
    unittest.main()
