"""Every e-CF type's request: pinned to its recorded form and valid against the Timbro SDK's schema."""

import json
import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parents[1] / "l10n_do_timbro"))
from invoice_validation import validate_invoice_request  # noqa: E402
from mapping import MappingError, build_issue_request  # noqa: E402

FIXTURE = Path(__file__).parent / "fixtures" / "invoice-requests.json"


def base(t, **kw):
    v = {
        "source_id": f"odoo:db:1:account.move:{t}",
        "source_version": "v1",
        "document_type": t,
        "issued_on": date(2026, 10, 15),
        "currency": "DOP",
        "amount_untaxed": "100.00",
        "amount_tax": "0.00",
        "amount_total": "100.00",
        "amount_non_billable": "0.00",
        "income_type": "01",
        "payment_type": "1",
        "lines": [
            {
                "source_line_id": "1",
                "description": "Servicio",
                "quantity": "1.00",
                "unit_price": "100.0000",
                "tax_treatment": "exempt",
                "measurement_unit": "43",
                "item_kind": "service",
            }
        ],
    }
    v.update(kw)
    return v


dom = {"identity_kind": "domestic", "tax_id": "101010101", "legal_name": "Buyer"}
cases = {
    "E31": base(
        "31",
        buyer={**dom, "email": "a@b.do", "address": "Calle 1"},
        payment_allocations=[{"method": "3", "amount": "100.00"}],
    ),
    "E31 credit": base("31", buyer=dom, payment_type="2", payment_due=date(2026, 11, 5)),
    "E32 anonymous": base(
        "32",
        lines=[
            {
                "source_line_id": "1",
                "description": "Café",
                "quantity": "2.00",
                "unit_price": "50.0000",
                "tax_treatment": "itbis_18",
                "tax_included": True,
                "measurement_unit": "43",
                "item_kind": "good",
                "internal_code": "CAFE",
            }
        ],
        amount_untaxed="84.75",
        amount_tax="15.25",
        amount_total="100.00",
    ),
    "E32 discount": base(
        "32",
        lines=[
            {
                "source_line_id": "1",
                "description": "Camisa",
                "quantity": "3.00",
                "unit_price": "19.9900",
                "discount": 12.5,
                "tax_treatment": "itbis_18",
                "tax_included": True,
                "measurement_unit": "43",
                "item_kind": "good",
            }
        ],
        amount_untaxed="44.47",
        amount_tax="8.00",
        amount_total="52.47",
    ),
    "E32 legal tip": base(
        "32",
        buyer={"identity_kind": "foreign", "foreign_identifier": "P1", "legal_name": "Tourist"},
        lines=[
            {
                "source_line_id": "1",
                "description": "Cena",
                "quantity": "1.00",
                "unit_price": "100.0000",
                "tax_treatment": "itbis_18",
                "measurement_unit": "43",
                "item_kind": "service",
                "additional_tax_codes": ["001"],
            }
        ],
        amount_tax="28.00",
        amount_total="128.00",
    ),
    "E33": base(
        "33",
        buyer=dom,
        affected_invoice_id="00000000-0000-4000-8000-000000000001",
        adjustment_reason="Ajuste",
        adjustment_correction="correct_amounts",
    ),
    "E34": base(
        "34",
        buyer=dom,
        affected_invoice_id="00000000-0000-4000-8000-000000000001",
        adjustment_reason="Devolución",
    ),
    "E34 credit": base(
        "34",
        buyer=dom,
        affected_invoice_id="00000000-0000-4000-8000-000000000001",
        adjustment_reason="Devolución",
        payment_type="2",
        payment_due=date(2026, 11, 5),
    ),
    "E41": base(
        "41",
        supplier={"identity_number": "40200000000", "legal_name": "Proveedor"},
        lines=[
            {
                "source_line_id": "1",
                "description": "Servicio",
                "quantity": "1.00",
                "unit_price": "100.0000",
                "tax_treatment": "itbis_18",
                "measurement_unit": "43",
                "item_kind": "service",
                "itbis_withheld": "18.00",
                "income_tax_withheld": "10.00",
            }
        ],
        amount_tax="18.00",
        amount_total="118.00",
    ),
    "E41 credit": base(
        "41",
        supplier={"identity_number": "40200000000", "legal_name": "Proveedor"},
        payment_type="2",
        payment_due=date(2026, 11, 5),
    ),
    "E43": base("43", payment_type=None),
    "E43 discount": base(
        "43",
        payment_type=None,
        lines=[
            {
                "source_line_id": "1",
                "description": "Servicio",
                "quantity": "1.00",
                "unit_price": "100.0000",
                "discount": 10,
                "tax_treatment": "exempt",
                "measurement_unit": "43",
                "item_kind": "service",
            }
        ],
        amount_untaxed="90.00",
        amount_total="90.00",
    ),
    "E44": base("44", buyer=dom, special_regime_basis={"basis_kind": "special_law", "authority_reference": "Ley 8-90"}),
    "E44 credit": base(
        "44",
        buyer=dom,
        special_regime_basis={"basis_kind": "special_law", "authority_reference": "Ley 8-90"},
        payment_type="2",
        payment_due=date(2026, 11, 5),
    ),
    "E45": base(
        "45", buyer=dom, government_entity_kind="central_government", government_authority_reference="DIGECOG-1"
    ),
    "E46": base(
        "46",
        buyer={"identity_kind": "foreign", "foreign_identifier": "X1", "legal_name": "Foreign"},
        export_eligibility={"exporter_kind": "national_exporter", "authority_reference": "EXP-1"},
        lines=[
            {
                "source_line_id": "1",
                "description": "Bien",
                "quantity": "1.00",
                "unit_price": "100.0000",
                "tax_treatment": "zero_rated",
                "measurement_unit": "43",
                "item_kind": "good",
            }
        ],
    ),
    "E47": base(
        "47",
        foreign_payee={"foreign_identifier": "X1", "legal_name": "Payee"},
        withholding_basis={"basis_kind": "dominican_source_income", "authority_reference": "Art. 305"},
        lines=[
            {
                "source_line_id": "1",
                "description": "Servicio",
                "quantity": "1.00",
                "unit_price": "100.0000",
                "tax_treatment": "exempt",
                "measurement_unit": "43",
                "item_kind": "service",
                "income_tax_withheld": "27.00",
            }
        ],
    ),
    "E47 credit": base(
        "47",
        foreign_payee={"foreign_identifier": "X1", "legal_name": "Payee"},
        withholding_basis={"basis_kind": "dominican_source_income", "authority_reference": "Art. 305"},
        payment_type="2",
        payment_due=date(2026, 11, 5),
    ),
}


class InvoiceRequestContractTests(unittest.TestCase):
    def test_every_document_type_builds_its_recorded_request_and_the_api_accepts_it(self):
        recorded = json.loads(FIXTURE.read_text())
        self.assertEqual(set(recorded), set(cases))
        for name, snapshot in cases.items():
            with self.subTest(name):
                request = build_issue_request(snapshot)
                validate_invoice_request(request)
                self.assertEqual(request, recorded[name])

    def test_a_type_without_line_discounts_refuses_a_discounted_price_beyond_four_decimals(self):
        snapshot = base("43", payment_type=None)
        snapshot["lines"][0] |= {"unit_price": "19.9900", "discount": 12.5}
        with self.assertRaises(MappingError) as refused:
            build_issue_request(snapshot)
        self.assertEqual(refused.exception.code, "unit_price_precision_unsupported")

    def test_e41_allows_1_pct_bovine_goods_isr_type_09_and_validates_ceiling(self):
        for isr_type in ("09", "9"):
            with self.subTest(isr_type=isr_type):
                snapshot = base(
                    "41",
                    supplier={"identity_number": "40200000000", "legal_name": "Ganadero"},
                    lines=[
                        {
                            "source_line_id": "1",
                            "description": "Ganado bovino",
                            "quantity": "1.00",
                            "unit_price": "1000.0000",
                            "tax_treatment": "exempt",
                            "measurement_unit": "43",
                            "item_kind": "good",
                            "itbis_withheld": "0.00",
                            "income_tax_withheld": "10.00",
                            "income_tax_withholding_types": [isr_type],
                        }
                    ],
                    amount_untaxed="1000.00",
                    amount_total="1000.00",
                )
                request = build_issue_request(snapshot)
                validate_invoice_request(request)
                self.assertEqual(request["items"][0]["kind"], "good")
                self.assertEqual(
                    request["items"][0]["withholding"], {"itbisAmount": "0.00", "incomeTaxAmount": "10.00"}
                )

        # Per-line half-up rounding: two RD$ 1,000.60 bovine lines allow 10.01 + 10.01 = 20.02.
        per_line_ceiling = base(
            "41",
            supplier={"identity_number": "40200000000", "legal_name": "Ganadero"},
            lines=[
                {
                    "source_line_id": "1",
                    "description": "Lote A",
                    "quantity": "1.00",
                    "unit_price": "1000.6000",
                    "tax_treatment": "exempt",
                    "measurement_unit": "43",
                    "item_kind": "good",
                    "itbis_withheld": "0.00",
                    "income_tax_withheld": "10.01",
                    "income_tax_withholding_types": ["09"],
                },
                {
                    "source_line_id": "2",
                    "description": "Lote B",
                    "quantity": "1.00",
                    "unit_price": "1000.6000",
                    "tax_treatment": "exempt",
                    "measurement_unit": "43",
                    "item_kind": "good",
                    "itbis_withheld": "0.00",
                    "income_tax_withheld": "10.01",
                    "income_tax_withholding_types": ["09"],
                },
            ],
            amount_untaxed="2001.20",
            amount_total="2001.20",
        )
        per_line_request = build_issue_request(per_line_ceiling)
        validate_invoice_request(per_line_request)
        self.assertEqual(
            [item["withholding"]["incomeTaxAmount"] for item in per_line_request["items"]],
            ["10.01", "10.01"],
        )

        # Two 33.33 lines withholding 0.34 and 0.33 fail on line 1 individually (0.34 > 0.33).
        multi_over = base(
            "41",
            supplier={"identity_number": "40200000000", "legal_name": "Ganadero"},
            lines=[
                {
                    "source_line_id": "1",
                    "description": "Lote A",
                    "quantity": "1.00",
                    "unit_price": "33.3300",
                    "tax_treatment": "exempt",
                    "measurement_unit": "43",
                    "item_kind": "good",
                    "itbis_withheld": "0.00",
                    "income_tax_withheld": "0.34",
                    "income_tax_withholding_types": ["09"],
                },
                {
                    "source_line_id": "2",
                    "description": "Lote B",
                    "quantity": "1.00",
                    "unit_price": "33.3300",
                    "tax_treatment": "exempt",
                    "measurement_unit": "43",
                    "item_kind": "good",
                    "itbis_withheld": "0.00",
                    "income_tax_withheld": "0.33",
                    "income_tax_withholding_types": ["09"],
                },
            ],
            amount_untaxed="66.66",
            amount_total="66.66",
        )
        with self.assertRaises(MappingError) as refused:
            build_issue_request(multi_over)
        self.assertEqual(refused.exception.code, "bovine_isr_exceeds_1_pct")
        self.assertEqual(refused.exception.params["withheld"], "RD$ 0.34")
        self.assertEqual(refused.exception.params["ceiling"], "RD$ 0.33")

        # Offset cross-line over/under withholding (1.01 + 0.99 on two RD$ 100 lines) fails on line 1.
        offset_lines = base(
            "41",
            supplier={"identity_number": "40200000000", "legal_name": "Ganadero"},
            lines=[
                {
                    "source_line_id": "1",
                    "description": "Lote A",
                    "quantity": "1.00",
                    "unit_price": "100.0000",
                    "tax_treatment": "exempt",
                    "measurement_unit": "43",
                    "item_kind": "good",
                    "itbis_withheld": "0.00",
                    "income_tax_withheld": "1.01",
                    "income_tax_withholding_types": ["09"],
                },
                {
                    "source_line_id": "2",
                    "description": "Lote B",
                    "quantity": "1.00",
                    "unit_price": "100.0000",
                    "tax_treatment": "exempt",
                    "measurement_unit": "43",
                    "item_kind": "good",
                    "itbis_withheld": "0.00",
                    "income_tax_withheld": "0.99",
                    "income_tax_withholding_types": ["09"],
                },
            ],
            amount_untaxed="200.00",
            amount_total="200.00",
        )
        with self.assertRaises(MappingError) as refused:
            build_issue_request(offset_lines)
        self.assertEqual(refused.exception.code, "bovine_isr_exceeds_1_pct")
        self.assertEqual(refused.exception.params["withheld"], "RD$ 1.01")
        self.assertEqual(refused.exception.params["ceiling"], "RD$ 1.00")

        # Foreign-currency offset lines (two USD 100 @ 60 withholding USD 1.01 and 0.99) fail on line 1.
        usd_offset = base(
            "41",
            currency="USD",
            exchange_rate="60.0000",
            supplier={"identity_number": "40200000000", "legal_name": "Ganadero"},
            lines=[
                {
                    "source_line_id": "1",
                    "description": "Lote A",
                    "quantity": "1.00",
                    "unit_price": "100.0000",
                    "tax_treatment": "exempt",
                    "measurement_unit": "43",
                    "item_kind": "good",
                    "itbis_withheld": "0.00",
                    "income_tax_withheld": "1.01",
                    "income_tax_withholding_types": ["09"],
                },
                {
                    "source_line_id": "2",
                    "description": "Lote B",
                    "quantity": "1.00",
                    "unit_price": "100.0000",
                    "tax_treatment": "exempt",
                    "measurement_unit": "43",
                    "item_kind": "good",
                    "itbis_withheld": "0.00",
                    "income_tax_withheld": "0.99",
                    "income_tax_withholding_types": ["09"],
                },
            ],
            amount_untaxed="200.00",
            amount_total="200.00",
        )
        with self.assertRaises(MappingError) as refused:
            build_issue_request(usd_offset)
        self.assertEqual(refused.exception.code, "bovine_isr_exceeds_1_pct")
        self.assertEqual(refused.exception.params["withheld"], "RD$ 60.60")
        self.assertEqual(refused.exception.params["ceiling"], "RD$ 60.00")

        # Discounted bovine goods line exceeding 1% ceiling fails with bovine_isr_exceeds_1_pct.
        over_ceiling = base(
            "41",
            supplier={"identity_number": "40200000000", "legal_name": "Ganadero"},
            lines=[
                {
                    "source_line_id": "1",
                    "description": "Ganado bovino",
                    "quantity": "1.00",
                    "unit_price": "1000.0000",
                    "discount": 50,
                    "tax_treatment": "exempt",
                    "measurement_unit": "43",
                    "item_kind": "good",
                    "itbis_withheld": "0.00",
                    "income_tax_withheld": "10.00",
                    "income_tax_withholding_types": ["09"],
                }
            ],
            amount_untaxed="500.00",
            amount_total="500.00",
        )
        with self.assertRaises(MappingError) as refused:
            build_issue_request(over_ceiling)
        self.assertEqual(refused.exception.code, "bovine_isr_exceeds_1_pct")

        # Foreign-currency bovine ceiling checks the allocated DOP amount against the fiscal DOP base.
        # USD 0.50 @ 60.0000 -> RD$ 30.00 base (ceiling RD$ 0.30); USD 0.01 withheld -> RD$ 0.60 -> rejected.
        usd_over_ceiling = base(
            "41",
            currency="USD",
            exchange_rate="60.0000",
            supplier={"identity_number": "40200000000", "legal_name": "Ganadero"},
            lines=[
                {
                    "source_line_id": "1",
                    "description": "Ganado bovino",
                    "quantity": "1.00",
                    "unit_price": "0.5000",
                    "tax_treatment": "exempt",
                    "measurement_unit": "43",
                    "item_kind": "good",
                    "itbis_withheld": "0.00",
                    "income_tax_withheld": "0.01",
                    "income_tax_withholding_types": ["09"],
                }
            ],
            amount_untaxed="0.50",
            amount_total="0.50",
        )
        with self.assertRaises(MappingError) as refused:
            build_issue_request(usd_over_ceiling)
        self.assertEqual(refused.exception.code, "bovine_isr_exceeds_1_pct")
        self.assertEqual(refused.exception.params["withheld"], "RD$ 0.60")
        self.assertEqual(refused.exception.params["ceiling"], "RD$ 0.30")

        # Thousands-scale error amounts format with RD$ prefix and comma grouping.
        large_over_ceiling = base(
            "41",
            supplier={"identity_number": "40200000000", "legal_name": "Ganadero"},
            lines=[
                {
                    "source_line_id": "1",
                    "description": "Ganado bovino",
                    "quantity": "1.00",
                    "unit_price": "125000.0000",
                    "tax_treatment": "exempt",
                    "measurement_unit": "43",
                    "item_kind": "good",
                    "itbis_withheld": "0.00",
                    "income_tax_withheld": "1250.01",
                    "income_tax_withholding_types": ["09"],
                }
            ],
            amount_untaxed="125000.00",
            amount_total="125000.00",
        )
        with self.assertRaises(MappingError) as refused:
            build_issue_request(large_over_ceiling)
        self.assertEqual(refused.exception.code, "bovine_isr_exceeds_1_pct")
        self.assertEqual(refused.exception.params["withheld"], "RD$ 1,250.01")
        self.assertEqual(refused.exception.params["ceiling"], "RD$ 1,250.00")

    def test_e41_rejects_ordinary_service_isr_on_goods_lines(self):
        for types in (None, [], ["01"], ["02"], ["01", "09"]):
            with self.subTest(types=types):
                line = {
                    "source_line_id": "1",
                    "description": "Mercancía",
                    "quantity": "1.00",
                    "unit_price": "1000.0000",
                    "tax_treatment": "exempt",
                    "measurement_unit": "43",
                    "item_kind": "good",
                    "itbis_withheld": "0.00",
                    "income_tax_withheld": "10.00",
                }
                if types is not None:
                    line["income_tax_withholding_types"] = types
                snapshot = base(
                    "41",
                    supplier={"identity_number": "40200000000", "legal_name": "Proveedor"},
                    lines=[line],
                    amount_untaxed="1000.00",
                    amount_total="1000.00",
                )
                with self.assertRaises(MappingError) as refused:
                    build_issue_request(snapshot)
                self.assertEqual(refused.exception.code, "income_tax_withholding_not_applicable")

    def test_e41_defaults_omitted_isr_to_zero_on_services_only(self):
        for isr_value in (None, "0.00"):
            with self.subTest(kind="service", isr_value=isr_value):
                line = {
                    "source_line_id": "1",
                    "description": "Servicio sin retención ISR",
                    "quantity": "1.00",
                    "unit_price": "1000.0000",
                    "tax_treatment": "itbis_18",
                    "measurement_unit": "43",
                    "item_kind": "service",
                    "itbis_withheld": "180.00",
                }
                if isr_value is not None:
                    line["income_tax_withheld"] = isr_value
                snapshot = base(
                    "41",
                    supplier={"identity_number": "40200000000", "legal_name": "Proveedor"},
                    lines=[line],
                    amount_untaxed="1000.00",
                    amount_tax="180.00",
                    amount_total="1180.00",
                )
                request = build_issue_request(snapshot)
                validate_invoice_request(request)
                self.assertEqual(
                    request["items"][0]["withholding"],
                    {"itbisAmount": "180.00", "incomeTaxAmount": "0.00"},
                )

        for isr_value in (None, "0.00"):
            with self.subTest(kind="good", isr_value=isr_value):
                line = {
                    "source_line_id": "1",
                    "description": "Mercancía exenta",
                    "quantity": "1.00",
                    "unit_price": "1000.0000",
                    "tax_treatment": "exempt",
                    "measurement_unit": "43",
                    "item_kind": "good",
                    "itbis_withheld": "0.00",
                }
                if isr_value is not None:
                    line["income_tax_withheld"] = isr_value
                snapshot = base(
                    "41",
                    supplier={"identity_number": "40200000000", "legal_name": "Proveedor"},
                    lines=[line],
                    amount_untaxed="1000.00",
                    amount_total="1000.00",
                )
                request = build_issue_request(snapshot)
                validate_invoice_request(request)
                self.assertEqual(request["items"][0]["withholding"], {"itbisAmount": "0.00"})
