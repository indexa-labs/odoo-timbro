import json
import sys
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1] / "l10n_do_timbro"))
from invoice_validation import validate_invoice_request  # noqa: E402
from mapping import (  # noqa: E402
    build_issue_request,
    fiscal_totals,
)


def snapshot(document_type="31", **changes):
    value = {
        "source_id": "odoo:1:sandbox:account.move:42",
        "source_version": "v1",
        "document_type": document_type,
        "currency": "DOP",
        "buyer": {"identity_kind": "domestic", "tax_id": "101010101", "legal_name": "Buyer"},
        "amount_untaxed": "100.00",
        "amount_tax": "18.00",
        "amount_total": "118.00",
        "amount_non_billable": "0.00",
        "income_type": "01",
        "payment_type": "1",
        "payment_allocations": [{"method": "1", "amount": "118.00"}],
        "lines": [
            {
                "source_line_id": "7",
                "description": "Coffee",
                "quantity": "1.00",
                "unit_price": "100.0000",
                "tax_treatment": "itbis_18",
                "measurement_unit": "43",
            }
        ],
    }
    value.update(changes)
    return value


class InvoiceMappingTests(unittest.TestCase):
    def test_e31_maps_to_canonical_invoice_request_and_source_coordinate(self):
        request = build_issue_request(snapshot())
        self.assertEqual(
            request,
            {
                "invoiceReference": "odoo:1:sandbox:account.move:42",
                "type": "E31",
                "source": {"id": "odoo:1:sandbox:account.move:42", "version": "v1"},
                "currency": "DOP",
                "incomeType": "01",
                "pdfLayout": "a4",
                "buyer": {"taxId": "101010101", "legalName": "Buyer"},
                "paymentTerms": {
                    "type": "immediate",
                    "allocations": [{"method": "cash", "amount": "118.00"}],
                },
                "items": [
                    {
                        "id": "7",
                        "description": "Coffee",
                        "quantity": "1.00",
                        "unit": "unit",
                        "kind": "good",
                        "unitPrice": "100.0000",
                        "tax": {"kind": "itbis_18", "included": False},
                    }
                ],
                "expectedTotals": {
                    "net": "100.00",
                    "tax": "18.00",
                    "total": "118.00",
                    "nonBillable": "0.00",
                },
            },
        )

    def test_a_line_sends_its_own_text_as_the_item_additional_description(self):
        line = snapshot()["lines"][0]

        def item(text):
            request = build_issue_request(snapshot(lines=[{**line, "additional_description": text}]))
            validate_invoice_request(request)
            return request["items"][0]

        options = "Borde: Relleno de queso\nSin cebolla"
        self.assertEqual(item(options)["additionalDescription"], options)
        for says_nothing_more in (None, False, "", " \n", "Coffee"):
            self.assertNotIn("additionalDescription", item(says_nothing_more))
        self.assertEqual(item("Sin\x00 hielo\x1b")["additionalDescription"], "Sin hielo")
        cut = item("palabra " * 200)["additionalDescription"]
        self.assertEqual(len(cut), 992)
        self.assertTrue(cut.endswith(" palabra…"))

    def test_a_credit_sale_sends_the_iso_due_date_the_api_accepts(self):
        for document_type in ("31", "32"):
            request = build_issue_request(
                snapshot(document_type, payment_type="2", payment_due=date(2026, 11, 5), payment_allocations=[])
            )
            self.assertEqual(request["paymentTerms"], {"type": "credit", "dueOn": "2026-11-05"})
            validate_invoice_request(request)

    def test_e32_buyer_variants_and_anonymous_buyer(self):
        domestic = build_issue_request(snapshot("32"))
        self.assertEqual(domestic["buyer"], {"kind": "domestic", "taxId": "101010101", "legalName": "Buyer"})
        foreign = build_issue_request(
            snapshot("32", buyer={"identity_kind": "foreign", "foreign_identifier": "X-1", "legal_name": "Buyer"})
        )
        self.assertEqual(foreign["buyer"], {"kind": "foreign", "foreignId": "X-1", "legalName": "Buyer"})
        anonymous = build_issue_request(snapshot("32", buyer={"identity_kind": "anonymous"}))
        self.assertNotIn("buyer", anonymous)


def line(quantity="1.00", unit_price="100.0000", indicator="1", included=False, codes=()):
    return {
        "quantity": quantity,
        "unit_price": unit_price,
        "billing_indicator": indicator,
        "tax_included": included,
        "additional_tax_codes": list(codes),
    }


class FiscalTotalsTests(unittest.TestCase):
    def totals(self, *lines):
        result = fiscal_totals(list(lines))
        return result.base, result.itbis, result.additional, result.total

    def test_a_price_that_includes_itbis_rounds_its_total_once_and_takes_the_tax_from_it(self):
        self.assertEqual(
            self.totals(line(unit_price="100.0000", included=True)),
            (Decimal("84.75"), Decimal("15.25"), Decimal("0.00"), Decimal("100.00")),
        )

    def test_included_lines_of_one_rate_are_rounded_together(self):
        self.assertEqual(
            self.totals(line(unit_price="25.0000", included=True), line(unit_price="25.0000", included=True)),
            (Decimal("42.37"), Decimal("7.63"), Decimal("0.00"), Decimal("50.00")),
        )

    def test_excluded_lines_round_once_from_the_exact_sum(self):
        self.assertEqual(
            self.totals(*[line(unit_price="0.9900") for _ in range(3)]),
            (Decimal("2.97"), Decimal("0.53"), Decimal("0.00"), Decimal("3.50")),
        )
        self.assertEqual(
            self.totals(line(quantity="2.00", unit_price="33.3333")),
            (Decimal("66.67"), Decimal("12.00"), Decimal("0.00"), Decimal("78.67")),
        )

    def test_a_half_cent_rounds_away_from_zero(self):
        self.assertEqual(
            self.totals(line(unit_price="0.2500")),
            (Decimal("0.25"), Decimal("0.05"), Decimal("0.00"), Decimal("0.30")),
        )

    def test_included_and_excluded_lines_of_one_rate_are_separate_groups(self):
        self.assertEqual(
            self.totals(line(unit_price="100.0000", included=True), line(unit_price="100.0000")),
            (Decimal("184.75"), Decimal("33.25"), Decimal("0.00"), Decimal("218.00")),
        )

    def test_rates_exempt_zero_rated_and_non_billable_lines_stay_apart(self):
        self.assertEqual(
            self.totals(
                line(unit_price="100.0000", indicator="2"),
                line(unit_price="10.0000", indicator="3"),
                line(unit_price="20.0000", indicator="4"),
                line(unit_price="50.0000", indicator="0"),
            ),
            (Decimal("130.00"), Decimal("16.00"), Decimal("0.00"), Decimal("146.00")),
        )

    def test_the_legal_tip_is_one_rounding_on_the_price_without_itbis(self):
        self.assertEqual(
            self.totals(line(unit_price="118.0000", included=True, codes=["001"])),
            (Decimal("100.00"), Decimal("18.00"), Decimal("10.00"), Decimal("128.00")),
        )
        self.assertEqual(
            self.totals(line(unit_price="100.0000", included=True, codes=["001"])),
            (Decimal("84.75"), Decimal("15.25"), Decimal("8.47"), Decimal("108.47")),
        )
        self.assertEqual(
            self.totals(
                line(unit_price="0.0500", codes=["001"]),
                line(unit_price="0.0500", codes=["001"]),
                line(unit_price="40.0000", indicator="4", codes=["001"]),
            ),
            (Decimal("40.10"), Decimal("0.02"), Decimal("4.01"), Decimal("44.13")),
        )

    def test_the_result_matches_odoo_20_round_globally_on_recorded_documents(self):
        fixture = json.loads((Path(__file__).parent / "fixtures" / "odoo-round-globally-vectors.json").read_text())
        indicators = {"i18": "1", "e18": "1", "i16": "2", "e16": "2", "zero": "3", "exempt": "4"}
        for index, vector in enumerate(fixture["vectors"]):
            lines = [
                line(
                    item["quantity"],
                    str(Decimal(item["unit_price"]) * (100 - Decimal(item["discount"])) / 100),
                    indicators[item["kind"]],
                    item["kind"] in {"i18", "i16"},
                    ["001"] if item["tip"] else [],
                )
                for item in vector["lines"]
            ]
            result = fiscal_totals(lines)
            self.assertEqual(
                (format(result.base, ".2f"), format(result.tax, ".2f"), format(result.total, ".2f")),
                (vector["untaxed"], vector["tax"], vector["total"]),
                f"vector {index}: {vector}",
            )

    def test_the_result_matches_an_independent_rational_computation(self):
        from fractions import Fraction

        def oracle(quantity, price, rate, included):
            amount = Fraction(quantity) * Fraction(price)
            if included:
                total = amount
                tax = amount * Fraction(rate) / (1 + Fraction(rate))
                return total, tax
            return amount, amount * Fraction(rate)

        def cents(value):
            return int((value * 100 + Fraction(1, 2)) // 1)

        quantities = ("1.00", "0.50", "2.00", "3.00", "12.50", "0.33")
        prices = ("0.9900", "25.0000", "33.3333", "100.0000", "7.1250", "0.0500", "118.0000")
        for rate_indicator, rate in (("1", "0.18"), ("2", "0.16")):
            for included in (False, True):
                for index in range(60):
                    chosen = [
                        (quantities[(index + step) % len(quantities)], prices[(index * 3 + step) % len(prices)])
                        for step in range(1 + index % 4)
                    ]
                    amounts = [Fraction(quantity) * Fraction(price) for quantity, price in chosen]
                    total_amount = sum(amounts, Fraction(0))
                    total, tax = oracle(1, total_amount, rate, included)
                    expected_tax = Decimal(cents(tax)).scaleb(-2)
                    expected_total = Decimal(cents(total)).scaleb(-2) + (0 if included else expected_tax)
                    result = fiscal_totals(
                        [line(quantity, price, rate_indicator, included) for quantity, price in chosen]
                    )
                    self.assertEqual((result.itbis, result.total), (expected_tax, expected_total), (chosen, rate))


if __name__ == "__main__":
    unittest.main()
