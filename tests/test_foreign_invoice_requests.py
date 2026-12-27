"""Foreign-priced invoice request mapping for supported Odoo document types."""

import json
import sys
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1] / "l10n_do_timbro"))
from invoice_validation import validate_invoice_request  # noqa: E402
from mapping import MappingError, build_issue_request  # noqa: E402

REQUEST_FIXTURE = Path(__file__).parent / "fixtures" / "invoice-requests.json"


def foreign_line(treatment="exempt", *, kind="service", price="100.0000", **changes):
    line = {
        "source_line_id": "1",
        "description": "Foreign service",
        "quantity": "1.00",
        "unit_price": price,
        "tax_treatment": treatment,
        "measurement_unit": "43",
        "item_kind": kind,
    }
    line.update(changes)
    return line


def foreign_snapshot(document_type, line, **changes):
    value = {
        "source_id": f"odoo:test:account.move:{document_type}",
        "source_version": "v1",
        "document_type": document_type,
        "issued_on": "2026-10-15",
        "currency": "USD",
        "exchange_rate": "58.2500",
        "amount_untaxed": "100.00",
        "amount_tax": "0.00",
        "amount_total": "100.00",
        "amount_non_billable": "0.00",
        "income_type": "01",
        "payment_type": None,
        "lines": [line],
    }
    value.update(changes)
    return value


class ForeignInvoiceRequestTests(unittest.TestCase):
    def test_supported_document_types_send_native_prices_and_the_new_currency_contract(self):
        cases = {
            "43": foreign_snapshot("43", foreign_line()),
            "44": foreign_snapshot(
                "44",
                foreign_line(),
                buyer={"identity_kind": "domestic", "tax_id": "101010101", "legal_name": "Buyer"},
                special_regime_basis={"basis_kind": "special_law", "authority_reference": "Ley 8-90"},
            ),
            "46": foreign_snapshot(
                "46",
                foreign_line("zero_rated", kind="good"),
                buyer={"identity_kind": "foreign", "foreign_identifier": "X1", "legal_name": "Buyer"},
                export_eligibility={"exporter_kind": "national_exporter", "authority_reference": "EXP-1"},
            ),
            "47": foreign_snapshot(
                "47",
                foreign_line(income_tax_withheld="5.00"),
                foreign_payee={"foreign_identifier": "X1", "legal_name": "Payee"},
                withholding_basis={"basis_kind": "dominican_source_income", "authority_reference": "Art. 305"},
            ),
        }
        for document_type, snapshot in cases.items():
            with self.subTest(document_type=document_type):
                request = build_issue_request(snapshot)
                validate_invoice_request(request)
                self.assertEqual(request["currency"], "USD")
                self.assertEqual(request["exchangeRate"], {"rate": "58.2500"})
                self.assertNotIn("foreignCurrency", request)
                self.assertEqual(request["items"][0]["unitPrice"], "100.0000")
                self.assertEqual(
                    request["expectedTotals"],
                    {
                        "net": "100.00",
                        "tax": "0.00",
                        "total": "100.00",
                        "nonBillable": "0.00",
                        "fiscal": {"net": "5825.00", "tax": "0.00", "total": "5825.00"},
                    },
                )

    def test_a_usd_tax_credit_invoice_carries_the_vector_dop_totals(self):
        # Vector C1: USD 150.0000 with 18% ITBIS included at 61.1168.
        snapshot = foreign_snapshot(
            "31",
            foreign_line("itbis_18", price="150.0000", tax_included=True),
            exchange_rate="61.1168",
            amount_untaxed="127.12",
            amount_tax="22.88",
            amount_total="150.00",
            buyer={"identity_kind": "domestic", "tax_id": "101010101", "legal_name": "Buyer"},
        )
        request = build_issue_request(snapshot)
        validate_invoice_request(request)
        self.assertEqual(request["currency"], "USD")
        self.assertEqual(request["exchangeRate"], {"rate": "61.1168"})
        self.assertEqual(request["expectedTotals"]["fiscal"], {"net": "7769.08", "tax": "1398.44", "total": "9167.52"})

    def test_a_foreign_consumer_invoice_is_refused_before_timbro(self):
        snapshot = foreign_snapshot("32", foreign_line("itbis_18", price="150.0000", tax_included=True))
        with self.assertRaises(MappingError) as raised:
            build_issue_request(snapshot)
        self.assertEqual(raised.exception.code, "consumer_invoice_currency_unsupported")
        self.assertEqual(str(raised.exception.action), "Change the invoice currency to DOP.")

    def test_dop_request_bytes_remain_the_recorded_request(self):
        snapshot = {
            "source_id": "odoo:db:1:account.move:43",
            "source_version": "v1",
            "document_type": "43",
            "issued_on": "2026-10-15",
            "currency": "DOP",
            "amount_untaxed": "100.00",
            "amount_tax": "0.00",
            "amount_total": "100.00",
            "amount_non_billable": "0.00",
            "payment_type": None,
            "lines": [foreign_line(description="Servicio")],
        }
        recorded = json.loads(REQUEST_FIXTURE.read_text())["E43"]
        self.assertEqual(build_issue_request(snapshot), recorded)

    def test_payment_allocations_and_e47_withholding_remain_dop(self):
        snapshot = foreign_snapshot(
            "44",
            foreign_line(),
            buyer={"identity_kind": "domestic", "tax_id": "101010101", "legal_name": "Buyer"},
            special_regime_basis={"basis_kind": "special_law", "authority_reference": "Ley 8-90"},
            payment_type="1",
            payment_allocations=[{"method": "1", "amount": "100.00"}],
        )
        request = build_issue_request(snapshot)
        validate_invoice_request(request)
        self.assertEqual(request["paymentTerms"]["allocations"], [{"method": "cash", "amount": "5825.00"}])

        e47 = foreign_snapshot(
            "47",
            foreign_line(income_tax_withheld="5.00"),
            foreign_payee={"foreign_identifier": "X1", "legal_name": "Payee"},
            withholding_basis={"basis_kind": "dominican_source_income", "authority_reference": "Art. 305"},
        )
        request = build_issue_request(e47)
        validate_invoice_request(request)
        self.assertEqual(request["items"][0]["incomeTaxWithheld"], "291.25")

    def test_payment_method_codes_use_the_public_invoice_enum_values(self):
        expected = [
            "cash",
            "bank_transfer",
            "card",
            "credit_sale",
            "gift_certificate",
            "barter",
            "credit_note",
            "other",
        ]
        for code, method in enumerate(expected, start=1):
            with self.subTest(code=code):
                snapshot = foreign_snapshot(
                    "44",
                    foreign_line(),
                    currency="DOP",
                    exchange_rate=None,
                    buyer={"identity_kind": "domestic", "tax_id": "101010101", "legal_name": "Buyer"},
                    special_regime_basis={"basis_kind": "special_law", "authority_reference": "Ley 8-90"},
                    payment_type="1",
                    payment_allocations=[{"method": str(code), "amount": "100.00"}],
                )
                request = build_issue_request(snapshot)
                validate_invoice_request(request)
                self.assertEqual(request["paymentTerms"]["allocations"][0]["method"], method)

    def test_foreign_payment_allocations_round_cumulatively_to_the_fiscal_total(self):
        snapshot = foreign_snapshot(
            "44",
            foreign_line(price="0.0300"),
            amount_untaxed="0.03",
            amount_total="0.03",
            buyer={"identity_kind": "domestic", "tax_id": "101010101", "legal_name": "Buyer"},
            special_regime_basis={"basis_kind": "special_law", "authority_reference": "Ley 8-90"},
            payment_type="1",
            payment_allocations=[
                {"method": "1", "amount": "0.01"},
                {"method": "3", "amount": "0.01"},
                {"method": "2", "amount": "0.01"},
            ],
        )

        request = build_issue_request(snapshot)
        validate_invoice_request(request)
        self.assertEqual(request["expectedTotals"]["fiscal"]["total"], "1.75")
        self.assertEqual(
            request["paymentTerms"]["allocations"],
            [
                {"method": "cash", "amount": "0.58"},
                {"method": "bank_transfer", "amount": "0.59"},
                {"method": "card", "amount": "0.58"},
            ],
        )

    def test_foreign_allocations_use_authoritative_dop_total_at_rate_precision_boundary(self):
        snapshot = foreign_snapshot(
            "44",
            foreign_line(price="1.0010", quantity="3.00"),
            exchange_rate="61.1168",
            amount_untaxed="3.00",
            amount_total="3.00",
            buyer={"identity_kind": "domestic", "tax_id": "101010101", "legal_name": "Buyer"},
            special_regime_basis={"basis_kind": "special_law", "authority_reference": "Ley 8-90"},
            payment_type="1",
            payment_allocations=[
                {"method": "1", "amount": "1.00"},
                {"method": "3", "amount": "1.00"},
                {"method": "2", "amount": "1.00"},
            ],
        )

        request = build_issue_request(snapshot)
        validate_invoice_request(request)
        self.assertEqual(request["expectedTotals"]["total"], "3.00")
        self.assertEqual(request["expectedTotals"]["fiscal"]["total"], "183.53")
        self.assertEqual(
            sum(Decimal(row["amount"]) for row in request["paymentTerms"]["allocations"]),
            Decimal(request["expectedTotals"]["fiscal"]["total"]),
        )

    def test_foreign_partial_allocations_are_not_scaled_to_the_fiscal_total(self):
        snapshot = foreign_snapshot(
            "44",
            foreign_line(price="3.0000"),
            amount_untaxed="3.00",
            amount_total="3.00",
            buyer={"identity_kind": "domestic", "tax_id": "101010101", "legal_name": "Buyer"},
            special_regime_basis={"basis_kind": "special_law", "authority_reference": "Ley 8-90"},
            payment_type="1",
            payment_allocations=[{"method": "1", "amount": "2.00"}],
        )

        with self.assertRaises(MappingError) as raised:
            build_issue_request(snapshot)
        self.assertEqual(raised.exception.code, "payment_allocation_total_mismatch")

    def test_foreign_currency_documents_refuse_rates_or_lines_outside_the_supported_contract(self):
        valid = foreign_snapshot("43", foreign_line())
        for rate in (None, "0", "61.11685", "1000"):
            with self.subTest(rate=rate):
                snapshot = {**valid, "exchange_rate": rate}
                with self.assertRaises(MappingError):
                    build_issue_request(snapshot)

    def test_c8_rate_and_line_refusals_hold_in_the_invoice_mapper(self):
        fixture = Path(__file__).parent / "fixtures" / "currency-vectors.json"
        refusal_vector = next(vector for vector in json.loads(fixture.read_text())["vectors"] if vector["id"] == "C8")
        rate_cases = [case for case in refusal_vector["cases"] if case["id"].startswith("C8-rate-")]
        for case in rate_cases:
            with self.subTest(case=case["id"]):
                snapshot = foreign_snapshot("43", foreign_line(), exchange_rate=case["input"]["exchangeRate"])
                with self.assertRaises(MappingError):
                    build_issue_request(snapshot)

        for case in (case for case in refusal_vector["cases"] if case["id"] in {"C8-legal-tip", "C8-non-billable"}):
            with self.subTest(case=case["id"]):
                lines = []
                for index, source_line in enumerate(case["input"]["lines"]):
                    line = foreign_line(
                        source_line["tax"]["kind"],
                        price=source_line["unitPrice"],
                        additional_tax_codes=["001"] if source_line.get("legalTip") else [],
                    )
                    line["source_line_id"] = str(index + 1)
                    line["quantity"] = source_line["quantity"]
                    lines.append(line)
                with self.assertRaises(MappingError):
                    build_issue_request(foreign_snapshot("43", lines[0], lines=lines))

        for changes in (
            {"additional_tax_codes": ["001"]},
            {"tax_treatment": "non_billable"},
        ):
            with self.subTest(changes=changes):
                snapshot = foreign_snapshot("43", foreign_line(**changes))
                with self.assertRaises(MappingError):
                    build_issue_request(snapshot)

    def test_foreign_e33_and_e34_notes_against_internal_originals_carry_their_currency_and_rate(self):
        debit = build_issue_request(
            foreign_snapshot(
                "33",
                foreign_line("itbis_18", price="10.0000"),
                exchange_rate="60.5000",
                amount_untaxed="10.00",
                amount_tax="1.80",
                amount_total="11.80",
                affected_invoice_id="00000000-0000-4000-8000-000000000031",
                adjustment_correction="correct_amounts",
                adjustment_reason="Cargo adicional",
            )
        )
        validate_invoice_request(debit)
        self.assertEqual(debit["currency"], "USD")
        self.assertEqual(debit["exchangeRate"], {"rate": "60.5000"})
        self.assertEqual(debit["expectedTotals"]["fiscal"], {"net": "605.00", "tax": "108.90", "total": "713.90"})

        credit = build_issue_request(
            foreign_snapshot(
                "34",
                foreign_line("itbis_18", price="10.0000"),
                currency="EUR",
                exchange_rate="66.2500",
                amount_untaxed="10.00",
                amount_tax="1.80",
                amount_total="11.80",
                affected_invoice_id="00000000-0000-4000-8000-000000000031",
                adjustment_correction="cancel",
                adjustment_reason="Anulación",
            )
        )
        validate_invoice_request(credit)
        self.assertEqual(credit["currency"], "EUR")
        self.assertEqual(credit["exchangeRate"], {"rate": "66.2500"})
        self.assertEqual(credit["expectedTotals"]["total"], "11.80")
        self.assertNotIn("fiscal", credit["expectedTotals"])

    def test_foreign_e41_converts_item_withholdings_to_dop_and_e45_carries_foreign_pricing(self):
        purchase = build_issue_request(
            foreign_snapshot(
                "41",
                {
                    **foreign_line("itbis_18", price="100.0000"),
                    "kind": "service",
                    "itbis_withheld": "18.00",
                    "income_tax_withheld": "15.00",
                },
                exchange_rate="60.5000",
                amount_untaxed="100.00",
                amount_tax="18.00",
                amount_total="118.00",
                supplier={"identity_number": "101010101", "legal_name": "Proveedor Informal"},
            )
        )
        validate_invoice_request(purchase)
        self.assertEqual(purchase["currency"], "USD")
        self.assertEqual(purchase["exchangeRate"], {"rate": "60.5000"})
        self.assertEqual(purchase["items"][0]["withholding"], {"itbisAmount": "1089.00", "incomeTaxAmount": "907.50"})
        self.assertEqual(purchase["expectedTotals"]["fiscal"], {"net": "6050.00", "tax": "1089.00", "total": "7139.00"})

        fractional_purchase = build_issue_request(
            foreign_snapshot(
                "41",
                {
                    **foreign_line("itbis_18", price="1.0100"),
                    "item_kind": "service",
                    "itbis_withheld": "0.18",
                    "income_tax_withheld": "0.15",
                },
                currency="USD",
                exchange_rate="60.5000",
                amount_untaxed="1.01",
                amount_tax="0.18",
                amount_total="1.19",
                supplier={"identity_number": "00112345678", "legal_name": "Suplidor"},
            )
        )
        validate_invoice_request(fractional_purchase)
        self.assertEqual(fractional_purchase["expectedTotals"]["fiscal"]["tax"], "11.00")
        self.assertEqual(fractional_purchase["items"][0]["withholding"]["itbisAmount"], "11.00")

        government = build_issue_request(
            foreign_snapshot(
                "45",
                foreign_line("itbis_18", price="100.0000"),
                currency="EUR",
                exchange_rate="66.0000",
                amount_untaxed="100.00",
                amount_tax="18.00",
                amount_total="118.00",
                buyer={"identity_kind": "domestic", "tax_id": "401007371", "legal_name": "Ministerio"},
                government_entity_kind="central_government",
                government_authority_reference="OC-2026-01",
            )
        )
        validate_invoice_request(government)
        self.assertEqual(government["currency"], "EUR")
        self.assertEqual(government["exchangeRate"], {"rate": "66.0000"})
        self.assertEqual(
            government["expectedTotals"]["fiscal"], {"net": "6600.00", "tax": "1188.00", "total": "7788.00"}
        )


class ExternalOriginalNoteTests(unittest.TestCase):
    def test_a_usd_credit_note_on_an_external_original_carries_its_exchange_rate(self):
        snapshot = foreign_snapshot(
            "34",
            foreign_line("itbis_18", price="10.0000"),
            exchange_rate="60.5000",
            amount_untaxed="10.00",
            amount_tax="1.80",
            amount_total="11.80",
            adjustment_correction="correct_amounts",
            adjustment_reason="Ajuste",
            buyer={"identity_kind": "domestic", "tax_id": "101010101", "legal_name": "Buyer"},
            external_original={"fiscal_number": "E310000001612", "issued_on": "2026-10-17", "total": "174.05"},
        )
        request = build_issue_request(snapshot)
        validate_invoice_request(request)
        self.assertEqual(request["currency"], "USD")
        self.assertEqual(request["exchangeRate"], {"rate": "60.5000"})
        self.assertEqual(request["expectedTotals"]["fiscal"], {"net": "605.00", "tax": "108.90", "total": "713.90"})

    def test_a_foreign_note_on_an_external_consumer_invoice_is_refused(self):
        snapshot = foreign_snapshot(
            "34",
            foreign_line("itbis_18", price="10.0000"),
            adjustment_correction="correct_amounts",
            adjustment_reason="Ajuste",
            external_original={"fiscal_number": "E320000000042", "issued_on": "2026-10-17", "total": "11.80"},
        )
        with self.assertRaises(MappingError) as raised:
            build_issue_request(snapshot)
        self.assertEqual(raised.exception.code, "consumer_invoice_currency_unsupported")
        self.assertEqual(str(raised.exception.action), "Change the note currency to DOP.")

    def test_a_credit_note_names_an_original_timbro_did_not_issue_by_its_e_ncf(self):
        snapshot = {
            "source_id": "odoo:test:account.move:34",
            "source_version": "v1",
            "document_type": "34",
            "currency": "DOP",
            "amount_untaxed": "100.00",
            "amount_tax": "18.00",
            "amount_total": "118.00",
            "amount_non_billable": "0.00",
            "income_type": "01",
            "payment_type": None,
            "adjustment_correction": "cancel",
            "adjustment_reason": "Devolución",
            "buyer": {"identity_kind": "domestic", "tax_id": "101010101", "legal_name": "Buyer"},
            "external_original": {"fiscal_number": "E310000001609", "issued_on": "2026-08-11", "total": "118.00"},
            "lines": [foreign_line("itbis_18", price="100.0000")],
        }
        request = build_issue_request(snapshot)
        validate_invoice_request(request)
        self.assertNotIn("originalInvoiceId", request)
        self.assertEqual(
            request["externalOriginal"],
            {
                "fiscalNumber": "E310000001609",
                "issuedOn": "2026-08-11",
                "buyer": {"kind": "domestic", "taxId": "101010101", "legalName": "Buyer"},
            },
        )


if __name__ == "__main__":
    unittest.main()
