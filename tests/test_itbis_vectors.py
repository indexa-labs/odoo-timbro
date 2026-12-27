"""Every shared ITBIS vector runs through the real mapping and must match exactly.

``fixtures/itbis-vectors.json`` is shared with Timbro and Checkout. Its expected
values come from the specification's reference implementation and agree with Odoo 20's
own tax engine. The connector predicts the header amounts (the Odoo side of the
contract); per-line ``MontoItem`` and line ITBIS are Timbro's alone.
"""

import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1] / "l10n_do_timbro"))
from mapping import check_fiscal_totals, snapshot_fiscal_totals  # noqa: E402

VECTORS = json.loads((Path(__file__).parent / "fixtures" / "itbis-vectors.json").read_text())["vectors"]
TREATMENT = {"itbis_18": "itbis_18", "itbis_16": "itbis_16", "zero_rated": "zero_rated", "exempt": "exempt"}


def hundredths_unit_price(amount: Decimal) -> Decimal:
    """The unit price that makes one hundredth of a unit cost the amount, exactly."""
    price = amount * 100
    if price != price.quantize(Decimal("0.0001")):
        raise AssertionError(f"{amount} cannot be a quantity of 0.01 at four decimals")
    return price.quantize(Decimal("0.0001"))


def snapshot_line(index: int, line: dict) -> dict:
    """The line as the connector snapshots it: quantity, unit price, and percent discount.

    Odoo discounts by a percentage only. A fixed discount or surcharge reaches the
    connector as the exact line amount, so it travels as 0.01 units at a hundred times the amount.
    """
    quantity, unit_price = Decimal(line["quantity"]), Decimal(line["unitPrice"])
    if "discountAmount" in line or "surchargeAmount" in line:
        discount, surcharge = Decimal(line.get("discountAmount", 0)), Decimal(line.get("surchargeAmount", 0))
        amount = quantity * unit_price - discount + surcharge
        quantity, unit_price = Decimal("0.01"), hundredths_unit_price(amount)
    return {
        "source_line_id": str(index),
        "description": f"Line {index}",
        "quantity": str(quantity),
        "unit_price": str(unit_price),
        "tax_treatment": TREATMENT[line["tax"]["kind"]],
        "tax_included": line["tax"]["included"],
        "additional_tax_codes": ["001"] if line["legalTip"] else [],
        "discount": line.get("discountPercent"),
    }


def vector_snapshot(vector: dict) -> dict:
    odoo = vector["odoo"]
    return {
        "source_id": "odoo:1:sandbox:account.move:42",
        "source_version": "v1",
        "document_type": "32",
        "currency": "DOP",
        "amount_untaxed": odoo["untaxed"],
        "amount_tax": odoo["tax"],
        "amount_total": odoo["total"],
        "payment_allocations": [{"method": "1", "amount": odoo["total"]}],
        "lines": [snapshot_line(index, line) for index, line in enumerate(vector["input"]["lines"])],
    }


class SharedItbisVectorTests(unittest.TestCase):
    def test_every_vector_matches_exactly(self):
        for vector in VECTORS:
            with self.subTest(vector=vector["id"]):
                expected = vector["expected"]
                totals = snapshot_fiscal_totals(vector_snapshot(vector))
                self.assertEqual(
                    totals.base,
                    Decimal(expected["montoGravadoTotal"]) + Decimal(expected["exempt"] or "0"),
                )
                self.assertEqual(totals.itbis, Decimal(expected["totalItbis"]))
                self.assertEqual(totals.additional, Decimal(expected["legalTip"] or "0"))
                self.assertEqual(totals.total, Decimal(expected["montoTotal"]))

    def test_every_vector_agrees_with_odoo_and_passes_the_pre_check(self):
        for vector in VECTORS:
            with self.subTest(vector=vector["id"]):
                odoo = vector["odoo"]
                totals = snapshot_fiscal_totals(vector_snapshot(vector))
                self.assertEqual(
                    (totals.base, totals.tax, totals.total),
                    (Decimal(odoo["untaxed"]), Decimal(odoo["tax"]), Decimal(odoo["total"])),
                )
                check_fiscal_totals(vector_snapshot(vector))


if __name__ == "__main__":
    unittest.main()
