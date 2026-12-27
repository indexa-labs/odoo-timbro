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
