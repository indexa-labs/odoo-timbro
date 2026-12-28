# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Exact ITBIS contract tests for partial refunds (ADR-0008)."""

from __future__ import annotations

import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock

ROOT = Path(__file__).parents[1]


def _pkg(name: str) -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.__path__ = []
    return mod


def _load_module(path: Path, name: str, *, package: str | None = None):
    mod = types.ModuleType(name)
    mod.__file__ = str(path)
    if package:
        mod.__package__ = package
    exec(compile(path.read_text("utf-8"), str(path), "exec"), mod.__dict__)  # noqa: S102
    return mod


class _ExactValidationError(Exception):
    pass


class _ExactUserError(Exception):
    pass


class _FakeCurrency:
    def __init__(self, name="DOP", decimal_places=2):
        self.name = name
        self.decimal_places = decimal_places

    def __eq__(self, other):
        return isinstance(other, _FakeCurrency) and self.name == other.name

    def round(self, amount):
        return round(float(amount), self.decimal_places)

    def compare_amounts(self, first, second):
        delta = self.round(first) - self.round(second)
        return (delta > 0) - (delta < 0)


DOP = _FakeCurrency("DOP", 2)
USD = _FakeCurrency("USD", 2)


class _FakeRecordSet(list):
    def __sub__(self, other):
        excluded = {id(item) for item in (other if isinstance(other, list) else [other])}
        return _FakeRecordSet([item for item in self if id(item) not in excluded])

    def __eq__(self, other):
        if isinstance(other, list):
            return super().__eq__(other)
        return len(self) == 1 and self[0] == other

    def __contains__(self, item):
        if isinstance(item, list):
            return len(item) == 1 and super().__contains__(item[0])
        return super().__contains__(item)

    def __getitem__(self, item):
        result = super().__getitem__(item)
        return _FakeRecordSet(result) if isinstance(item, slice) else result

    def filtered(self, predicate):
        return _FakeRecordSet([item for item in self if predicate(item)])

    def filtered_domain(self, domain):
        items = list(self)
        for field, op, value in domain:
            if "." in field:
                continue
            if op == "=":
                items = [item for item in items if getattr(item, field) == value]
            elif op == "<":
                items = [item for item in items if getattr(item, field) < value]
            elif op == ">=":
                items = [item for item in items if getattr(item, field) >= value]
        return _FakeRecordSet(items)

    def mapped(self, name):
        return [getattr(item, name) for item in self]

    def browse(self):
        return _FakeRecordSet()

    @property
    def ids(self):
        return [item.id for item in self]

    @property
    def invoice_ids(self):
        notes = []
        for item in self:
            notes.extend(item.invoice_ids)
        return _FakeRecordSet(notes)

    @property
    def amount(self):
        return self[0].amount

    @property
    def amount_tax(self):
        return self[0].amount_tax

    @property
    def transaction_id(self):
        return self[0].transaction_id

    def __getattr__(self, name):
        if len(self) == 1:
            return getattr(self[0], name)
        raise AttributeError(name)


def _tax(indicator=False, *, additional_code=False, is_withholding=False, tax_id=1, xmlid=""):
    group = types.SimpleNamespace(id=tax_id, xmlid=xmlid) if xmlid else None
    return types.SimpleNamespace(
        id=tax_id,
        l10n_do_invoicing_indicator=indicator,
        l10n_do_additional_tax_code=additional_code,
        is_withholding_tax=is_withholding,
        tax_group_id=group,
    )


def _tax_line(
    amount, indicator=False, *, additional_code=False, is_withholding=False, direction_sign=1, tax_id=1, xmlid=""
):
    return types.SimpleNamespace(
        display_type="tax",
        tax_line_id=_tax(
            indicator,
            additional_code=additional_code,
            is_withholding=is_withholding,
            tax_id=tax_id,
            xmlid=xmlid,
        ),
        amount_currency=direction_sign * amount,
    )


class _FakeMove:
    _next_id = 1

    def __init__(
        self,
        *,
        amount_total,
        amount_tax,
        move_type="out_invoice",
        state="posted",
        currency=DOP,
        reversed_entry_id=None,
        timbro_invoice_id=None,
        status="accepted",
        tax_lines=None,
    ):
        self.id = _FakeMove._next_id
        _FakeMove._next_id += 1
        self.amount_total = amount_total
        self.amount_tax = amount_tax
        self.move_type = move_type
        self.state = state
        self.currency_id = currency
        self.reversed_entry_id = reversed_entry_id
        self.timbro_invoice_id = timbro_invoice_id or f"inv_{self.id}"
        self.timbro_invoice_status = status
        self.direction_sign = 1 if move_type == "out_refund" else -1
        if tax_lines is not None:
            self.line_ids = _FakeRecordSet(tax_lines)
        elif amount_tax:
            self.line_ids = _FakeRecordSet([_tax_line(amount_tax, "1", direction_sign=self.direction_sign)])
        else:
            self.line_ids = _FakeRecordSet()

    def __eq__(self, other):
        if isinstance(other, _FakeRecordSet):
            return len(other) == 1 and self is other[0]
        return super().__eq__(other)


class _FakeEnv:
    lang = "en_US"

    def __init__(self, moves=()):
        self.moves = list(moves)

    def _(self, text, **kwargs):
        return text % kwargs if kwargs else text

    def __getitem__(self, model_name):
        if model_name == "account.move":
            moves = self.moves

            class _MoveModel(_FakeRecordSet):
                def search(self, domain):
                    found = list(moves)
                    for field, op, value in domain:
                        if op == "=":
                            found = [
                                m
                                for m in found
                                if (
                                    m.reversed_entry_id.id
                                    if field == "reversed_entry_id" and m.reversed_entry_id
                                    else getattr(m, field, None)
                                )
                                == value
                            ]
                        elif op == "not in":
                            found = [m for m in found if getattr(m, field) not in value]
                    return _FakeRecordSet(found)

            return _MoveModel()
        raise KeyError(model_name)


class _FakePosTaxes(list):
    def __init__(self, items, computed_taxes):
        super().__init__(items)
        self._computed_taxes = computed_taxes

    def flatten_taxes_hierarchy(self):
        return list(self)

    def compute_all(self, *_args, **_kwargs):
        return {"taxes": list(self._computed_taxes)}


class RefundItbisContractTests(unittest.TestCase):
    def setUp(self):
        self._saved_modules = {name: sys.modules.get(name) for name in list(sys.modules)}
        odoo = _pkg("odoo")
        odoo.api = types.SimpleNamespace(
            model=lambda fn: fn,
            model_create_multi=lambda fn: fn,
            depends=lambda *a: lambda fn: fn,
            onchange=lambda *a: lambda fn: fn,
        )

        class _DateField:
            def __call__(self, *a, **k):
                return None

            to_string = staticmethod(lambda v: str(v))

        odoo.fields = types.SimpleNamespace(
            Many2one=lambda *a, **k: None,
            Integer=lambda *a, **k: None,
            Date=_DateField(),
        )
        odoo.models = types.SimpleNamespace(Model=object, TransientModel=object)
        odoo.exceptions = types.SimpleNamespace(
            AccessError=PermissionError,
            UserError=_ExactUserError,
            ValidationError=_ExactValidationError,
        )
        odoo.tools = _pkg("odoo.tools")
        odoo.tools.urls = types.SimpleNamespace(urljoin=lambda base, path: base + path)
        odoo.addons = _pkg("odoo.addons")
        odoo.addons.payment = _pkg("odoo.addons.payment")
        odoo.addons.payment.utils = types.SimpleNamespace(extract_url_params=lambda url: {})
        odoo.addons.timbro = _pkg("odoo.addons.timbro")
        odoo.addons.timbro.models = _pkg("odoo.addons.timbro.models")
        odoo.addons.timbro.models.client = types.SimpleNamespace(error_text=lambda e, env: str(e))
        odoo.addons.l10n_do_timbro = _pkg("odoo.addons.l10n_do_timbro")
        odoo.addons.l10n_do_timbro.models = _pkg("odoo.addons.l10n_do_timbro.models")
        odoo.addons.l10n_do_timbro.models.projection = types.SimpleNamespace(
            ACCEPTED_INVOICE_STATUSES=frozenset({"accepted", "accepted_with_findings"})
        )
        odoo.addons.l10n_do_timbro.models.client = types.SimpleNamespace(APPLICATION="odoo-l10n_do_timbro/20.0")
        odoo.addons.l10n_do_timbro.mapping = types.SimpleNamespace(
            SUPPORTED_DOCUMENT_TYPES=("31", "32", "33", "34", "41", "43", "44", "45", "46", "47")
        )
        odoo.addons.payment_timbro = _pkg("odoo.addons.payment_timbro")
        odoo.addons.payment_timbro.controllers = _pkg("odoo.addons.payment_timbro.controllers")
        odoo.addons.payment_timbro.controllers.main = types.SimpleNamespace(RETURN_ROUTE="/payment/timbro/return")
        odoo.addons.pos_timbro = _pkg("odoo.addons.pos_timbro")
        odoo.addons.pos_timbro.models = _pkg("odoo.addons.pos_timbro.models")

        for name, mod in {
            "odoo": odoo,
            "odoo.api": odoo.api,
            "odoo.fields": odoo.fields,
            "odoo.models": odoo.models,
            "odoo.exceptions": odoo.exceptions,
            "odoo.tools": odoo.tools,
            "odoo.tools.urls": odoo.tools.urls,
            "odoo.addons": odoo.addons,
            "odoo.addons.payment": odoo.addons.payment,
            "odoo.addons.payment.utils": odoo.addons.payment.utils,
            "odoo.addons.timbro": odoo.addons.timbro,
            "odoo.addons.timbro.models": odoo.addons.timbro.models,
            "odoo.addons.timbro.models.client": odoo.addons.timbro.models.client,
            "odoo.addons.l10n_do_timbro": odoo.addons.l10n_do_timbro,
            "odoo.addons.l10n_do_timbro.models": odoo.addons.l10n_do_timbro.models,
            "odoo.addons.l10n_do_timbro.models.projection": odoo.addons.l10n_do_timbro.models.projection,
            "odoo.addons.l10n_do_timbro.models.client": odoo.addons.l10n_do_timbro.models.client,
            "odoo.addons.l10n_do_timbro.mapping": odoo.addons.l10n_do_timbro.mapping,
            "odoo.addons.payment_timbro": odoo.addons.payment_timbro,
            "odoo.addons.payment_timbro.controllers": odoo.addons.payment_timbro.controllers,
            "odoo.addons.payment_timbro.controllers.main": odoo.addons.payment_timbro.controllers.main,
            "odoo.addons.pos_timbro": odoo.addons.pos_timbro,
            "odoo.addons.pos_timbro.models": odoo.addons.pos_timbro.models,
        }.items():
            sys.modules[name] = mod

        self.utils = _load_module(
            ROOT / "payment_timbro" / "utils.py",
            "odoo.addons.payment_timbro.utils",
            package="odoo.addons.payment_timbro",
        )
        sys.modules["odoo.addons.payment_timbro.utils"] = self.utils
        self.pt_mod = _load_module(
            ROOT / "payment_timbro" / "models" / "payment_transaction.py",
            "odoo.addons.payment_timbro.models.payment_transaction",
            package="odoo.addons.payment_timbro.models",
        )
        self.pti_mod = _load_module(
            ROOT / "payment_timbro_invoicing" / "models" / "payment_transaction.py",
            "odoo.addons.payment_timbro_invoicing.models.payment_transaction",
            package="odoo.addons.payment_timbro_invoicing.models",
        )
        sys.modules["odoo.addons.pos_timbro.models.checkout_client"] = _load_module(
            ROOT / "pos_timbro" / "models" / "checkout_client.py",
            "odoo.addons.pos_timbro.models.checkout_client",
            package="odoo.addons.pos_timbro.models",
        )
        self.pos_mod = _load_module(
            ROOT / "pos_timbro" / "models" / "pos_payment_method.py",
            "odoo.addons.pos_timbro.models.pos_payment_method",
            package="odoo.addons.pos_timbro.models",
        )
        self.seq_mod = _load_module(
            ROOT / "l10n_do_timbro" / "wizards" / "sequence_record.py",
            "odoo.addons.l10n_do_timbro.wizards.sequence_record",
            package="odoo.addons.l10n_do_timbro.wizards",
        )

        class CombinedPT(self.pti_mod.PaymentTransaction, self.pt_mod.PaymentTransaction):
            pass

        self.BasePT = self.pt_mod.PaymentTransaction
        self.CombinedPT = CombinedPT
        self.PosMethod = self.pos_mod.PosPaymentMethod
        self.SeqWizard = self.seq_mod.SequenceRecord

    def tearDown(self):
        for name in list(sys.modules):
            if name not in self._saved_modules:
                sys.modules.pop(name, None)
        for name, mod in self._saved_modules.items():
            if mod is not None:
                sys.modules[name] = mod

    def _tx(self, cls=None, *, env=None, currency=DOP, **attrs):
        tx = (cls or self.BasePT)()
        tx.env = env or _FakeEnv()
        tx.provider_code = "timbro"
        tx.currency_id = currency
        tx.invoice_ids = _FakeRecordSet()
        tx.child_transaction_ids = _FakeRecordSet()
        tx.source_transaction_id = None
        tx.operation = "online_redirect"
        tx.provider_reference = "pay_1"
        tx.reference = "TX-1"
        tx.amount = 118.0
        tx.state = "done"
        for k, v in attrs.items():
            setattr(tx, k, v)
        return tx

    def _client(self, *, payment=None):
        client = MagicMock()
        client.payments.retrieve.return_value = payment or {"id": "pay_1", "tax": {"includedAmount": "18.00"}}
        return client

    def _pos_method(self, order, client):
        captured = []
        fake_env = MagicMock()
        fake_env._ = _FakeEnv()._
        fake_env.__getitem__.return_value.search.return_value = order
        method = self.PosMethod()
        method.env = fake_env
        method.id = 1
        method.ids = [1]
        method.company_id = types.SimpleNamespace(id=1, currency_id=DOP)
        method._timbro_checkout_check_access = lambda: None

        def _exec(op):
            client.refunds.create = lambda req: captured.append(req) or {"id": "ref_1", "status": "succeeded"}
            return op(client)

        method._timbro_checkout = _exec
        return method, captured

    def test_remaining_balance_fallback_removed_per_adr0008(self):
        self.assertFalse(hasattr(self.utils, "timbro_remaining_refund_tax"))

    def test_timbro_tax_is_itbis_uses_invoicing_indicators_additional_codes_and_withholding(self):
        for indicator in ("1", "2", "3"):
            self.assertTrue(
                self.utils.timbro_tax_is_itbis(types.SimpleNamespace(l10n_do_invoicing_indicator=indicator))
            )
        for indicator in ("0", "4"):
            self.assertFalse(
                self.utils.timbro_tax_is_itbis(types.SimpleNamespace(l10n_do_invoicing_indicator=indicator))
            )
        self.assertFalse(self.utils.timbro_tax_is_itbis(types.SimpleNamespace(l10n_do_additional_tax_code="001")))
        self.assertFalse(self.utils.timbro_tax_is_itbis(types.SimpleNamespace(is_withholding_tax=True)))
        self.assertIsNone(self.utils.timbro_tax_is_itbis(types.SimpleNamespace()))

    def test_credit_note_itbis_excludes_legal_tip_and_rejects_unclassified_taxes(self):
        inv = _FakeMove(amount_total=128.0, amount_tax=28.0)
        note_with_tip = _FakeMove(
            amount_total=64.0,
            amount_tax=14.0,
            move_type="out_refund",
            reversed_entry_id=inv,
            tax_lines=[
                _tax_line(9.0, "1", direction_sign=1, tax_id=1),
                _tax_line(5.0, additional_code="001", direction_sign=1, tax_id=2),
            ],
        )
        env = _FakeEnv([inv, note_with_tip])
        source = self._tx(self.CombinedPT, env=env, amount=128.0, invoice_ids=_FakeRecordSet([inv]))
        refund = self._tx(
            self.CombinedPT,
            env=env,
            operation="refund",
            reference="REF-TIP",
            amount=-64.0,
            source_transaction_id=source,
            invoice_ids=_FakeRecordSet([note_with_tip]),
        )
        self.assertEqual(refund._timbro_refund_request()["taxAmount"], {"currency": "DOP", "value": "9.00"})

        # Credit note with tax group xmlid fallback (no l10n_do_invoicing_indicator) works for ITBIS 16% + ISC.
        note_group = _FakeMove(
            amount_total=63.0,
            amount_tax=13.0,
            move_type="out_refund",
            reversed_entry_id=inv,
            tax_lines=[
                _tax_line(8.0, False, direction_sign=1, tax_id=10, xmlid="account.1_tax_group_itbis_16"),
                _tax_line(5.0, False, direction_sign=1, tax_id=11, xmlid="account.1_tax_group_isc"),
            ],
        )
        refund_group = self._tx(
            self.CombinedPT,
            env=env,
            operation="refund",
            reference="REF-GROUP",
            amount=-63.0,
            source_transaction_id=source,
            invoice_ids=_FakeRecordSet([note_group]),
        )
        self.assertEqual(refund_group._timbro_refund_request()["taxAmount"], {"currency": "DOP", "value": "8.00"})

        # Unclassified tax line fails closed.
        note_unclassified = _FakeMove(
            amount_total=59.0,
            amount_tax=9.0,
            move_type="out_refund",
            reversed_entry_id=inv,
            tax_lines=[_tax_line(9.0, False, direction_sign=1, tax_id=99)],
        )
        refund_unclassified = self._tx(
            self.CombinedPT,
            env=env,
            operation="refund",
            reference="REF-UNCLASSIFIED",
            amount=-59.0,
            source_transaction_id=source,
            invoice_ids=_FakeRecordSet([note_unclassified]),
        )
        with self.assertRaisesRegex(_ExactValidationError, "Classify every tax"):
            refund_unclassified._timbro_refund_request()

        # Credit note with no tax lines and zero amount_tax proves 0.00 ITBIS.
        note_exempt = _FakeMove(
            amount_total=50.0,
            amount_tax=0.0,
            move_type="out_refund",
            reversed_entry_id=inv,
            tax_lines=[],
        )
        refund_exempt = self._tx(
            self.CombinedPT,
            env=env,
            operation="refund",
            reference="REF-EXEMPT",
            amount=-50.0,
            source_transaction_id=source,
            invoice_ids=_FakeRecordSet([note_exempt]),
        )
        self.assertEqual(refund_exempt._timbro_refund_request()["taxAmount"], {"currency": "DOP", "value": "0.00"})

    def test_ambiguous_credit_notes_raise_validation_error_directly(self):
        inv = _FakeMove(amount_total=118.0, amount_tax=18.0)
        note_a = _FakeMove(amount_total=59.0, amount_tax=9.0, move_type="out_refund", reversed_entry_id=inv)
        note_b = _FakeMove(amount_total=59.0, amount_tax=0.0, move_type="out_refund", reversed_entry_id=inv)
        env = _FakeEnv([inv, note_a, note_b])
        source = self._tx(self.CombinedPT, env=env, amount=118.0, invoice_ids=_FakeRecordSet([inv]))

        # Ambiguous auto-matched credit notes in payment_timbro_invoicing raise directly (no fallthrough).
        refund_auto = self._tx(
            self.CombinedPT,
            env=env,
            operation="refund",
            reference="REF-AMBIG-AUTO",
            amount=-59.0,
            source_transaction_id=source,
        )
        with self.assertRaisesRegex(_ExactValidationError, "Multiple posted credit notes"):
            refund_auto._timbro_refund_request(
                client=self._client(payment={"id": "pay_1", "tax": {"includedAmount": "0.00"}})
            )

        # Ambiguous explicitly linked credit notes in payment_timbro raise directly.
        refund_linked = self._tx(
            self.BasePT,
            env=env,
            operation="refund",
            reference="REF-AMBIG-LINKED",
            amount=-59.0,
            source_transaction_id=source,
            invoice_ids=_FakeRecordSet([note_a, note_b]),
        )
        with self.assertRaisesRegex(_ExactValidationError, "Multiple posted credit notes"):
            refund_linked._timbro_refund_request()

    def test_linked_credit_note_must_reverse_collected_invoice(self):
        inv_1 = _FakeMove(amount_total=118.0, amount_tax=18.0)
        inv_2 = _FakeMove(amount_total=118.0, amount_tax=18.0)
        wrong_note = _FakeMove(amount_total=59.0, amount_tax=9.0, move_type="out_refund", reversed_entry_id=inv_2)
        env = _FakeEnv([inv_1, inv_2, wrong_note])
        source = self._tx(self.CombinedPT, env=env, amount=118.0, invoice_ids=_FakeRecordSet([inv_1]))
        refund = self._tx(
            self.CombinedPT,
            env=env,
            operation="refund",
            reference="REF-WRONG-INV",
            amount=-59.0,
            source_transaction_id=source,
            invoice_ids=_FakeRecordSet([wrong_note]),
        )
        with self.assertRaisesRegex(_ExactValidationError, "does not reverse the invoice"):
            refund._timbro_refund_request()

    def test_partial_refund_never_uses_remaining_balance_residual(self):
        inv = _FakeMove(amount_total=118.0, amount_tax=18.0)
        prior_note = _FakeMove(amount_total=59.0, amount_tax=8.99, move_type="out_refund", reversed_entry_id=inv)
        env = _FakeEnv([inv, prior_note])
        source = self._tx(self.CombinedPT, env=env, amount=118.0, invoice_ids=_FakeRecordSet([inv]))
        prior_refund = self._tx(
            self.CombinedPT,
            env=env,
            operation="refund",
            reference="REF-1",
            amount=-59.0,
            source_transaction_id=source,
            invoice_ids=_FakeRecordSet([prior_note]),
        )
        second_refund = self._tx(
            self.CombinedPT,
            env=env,
            operation="refund",
            reference="REF-2",
            amount=-59.0,
            source_transaction_id=source,
        )
        source.child_transaction_ids = _FakeRecordSet([prior_refund, second_refund])
        client = self._client(payment={"id": "pay_1", "tax": {"includedAmount": "18.00"}})

        with self.assertRaisesRegex(_ExactValidationError, "exact ITBIS"):
            second_refund._timbro_refund_request(client=client)
        client.refunds.list.assert_not_called()

    def test_zero_tax_source_payment_proves_zero_itbis(self):
        source = self._tx(self.BasePT, amount=100.0, provider_reference="pay_exempt")
        refund = self._tx(
            self.BasePT,
            operation="refund",
            reference="REF-ZERO",
            amount=-40.0,
            source_transaction_id=source,
        )
        client = self._client(payment={"id": "pay_exempt", "tax": {"includedAmount": "0.00"}})
        self.assertEqual(
            refund._timbro_refund_request(client=client)["taxAmount"],
            {"currency": "DOP", "value": "0.00"},
        )
        client.refunds.list.assert_not_called()

    def test_pos_refund_itbis_excludes_legal_tip_and_refuses_residual_inference(self):
        sale_line = types.SimpleNamespace(uuid="sale-1", amount=200.0, transaction_id="pay_pos_1")

        # Return order with ITBIS 18% + 10% legal tip sends ONLY ITBIS (18.00), not aggregate amount_tax (28.00).
        itbis_tax = _tax("1", tax_id=1)
        tip_tax = _tax(additional_code="001", tax_id=2)
        pos_taxes = _FakePosTaxes([itbis_tax, tip_tax], [{"id": 1, "amount": 18.0}, {"id": 2, "amount": 10.0}])
        order_line = types.SimpleNamespace(
            tax_ids_after_fiscal_position=pos_taxes, price_unit=100.0, discount=0.0, qty=-1.0, product_id=None
        )
        refund_line = types.SimpleNamespace(uuid="ret-tip", amount=-128.0, transaction_id=False, payment_method_id=1)
        order_tip = types.SimpleNamespace(
            amount_total=-128.0,
            amount_tax=-28.0,
            lines=[order_line],
            partner_id=None,
            payment_ids=_FakeRecordSet([refund_line]),
            refunded_order_id=types.SimpleNamespace(payment_ids=_FakeRecordSet([sale_line])),
        )
        client = self._client()
        method, captured = self._pos_method(order_tip, client)
        method.create_timbro_refund("order-tip", "ret-tip")
        self.assertEqual(captured[0]["taxAmount"], {"currency": "DOP", "value": "18.00"})
        client.payments.retrieve.assert_not_called()

        # Return order with unclassified tax raises ValidationError.
        unclassified_tax = _tax(False, tax_id=99)
        bad_line = types.SimpleNamespace(
            tax_ids_after_fiscal_position=_FakePosTaxes([unclassified_tax], [{"id": 99, "amount": 18.0}]),
            price_unit=100.0,
            discount=0.0,
            qty=-1.0,
            product_id=None,
        )
        refund_bad = types.SimpleNamespace(uuid="ret-bad", amount=-118.0, transaction_id=False, payment_method_id=1)
        order_bad = types.SimpleNamespace(
            amount_total=-118.0,
            amount_tax=-18.0,
            lines=[bad_line],
            partner_id=None,
            payment_ids=_FakeRecordSet([refund_bad]),
            refunded_order_id=types.SimpleNamespace(payment_ids=_FakeRecordSet([sale_line])),
        )
        method, captured = self._pos_method(order_bad, self._client())
        with self.assertRaisesRegex(_ExactValidationError, "Classify every tax"):
            method.create_timbro_refund("order-bad", "ret-bad")
        self.assertEqual(captured, [])

        # Split taxed return refuses residual inference even if completing remaining balance.
        refund_split = types.SimpleNamespace(uuid="ret-split", amount=-59.0, transaction_id=False, payment_method_id=1)
        sale_118 = types.SimpleNamespace(uuid="sale-118", amount=118.0, transaction_id="pay_pos_118")
        order_split = types.SimpleNamespace(
            amount_total=-118.0,
            amount_tax=-18.0,
            lines=[],
            partner_id=None,
            payment_ids=_FakeRecordSet([refund_split]),
            refunded_order_id=types.SimpleNamespace(payment_ids=_FakeRecordSet([sale_118])),
        )
        client = self._client(payment={"id": "pay_pos_118", "tax": {"includedAmount": "18.00"}})
        method, captured = self._pos_method(order_split, client)
        with self.assertRaisesRegex(_ExactValidationError, "exact ITBIS"):
            method.create_timbro_refund("order-split", "ret-split")
        self.assertEqual(captured, [])
        client.refunds.list.assert_not_called()

    def test_sequence_record_wizard_uses_record_sequences(self):
        integration = MagicMock(mode="live")
        admin_client = MagicMock()
        business = {"id": "biz_1", "capabilities": {}}
        admin_client.business.record_sequences.return_value = {
            "object": "business_sequence_recording",
            "sequences": [],
            "business": business,
        }
        wizard = self.SeqWizard()
        wizard.ensure_one = lambda: None
        wizard.env = _FakeEnv()
        wizard.document_type_id = types.SimpleNamespace(doc_code_prefix="E45")
        wizard.first_number = 1
        wizard.last_number = 100
        wizard.expires_on = None
        wizard.company_id = types.SimpleNamespace(
            _timbro_integration=lambda: integration,
            _timbro_admin_client=lambda application: admin_client,
        )

        wizard.action_record()

        admin_client.business.record_sequences.assert_called_once_with(
            {"sequences": [{"documentType": "E45", "firstNumber": 1, "lastNumber": 100, "expiresOn": None}]}
        )
        admin_client.business.record_sequence.assert_not_called()
        integration._apply_business.assert_called_once_with(business)

    def test_sequence_record_wizard_reports_range_overlap_replaces_conflict_clearly(self):
        from timbro_sdk import ConflictError

        integration = MagicMock(mode="live")
        admin_client = MagicMock()
        conflict = ConflictError(
            "Sequence range overlaps an existing E45 sequence; pass replaces to supersede it.",
            status=409,
            title="Conflict",
            code="sequence_range_overlap",
            request_id="req_seq_overlap_1",
        )
        admin_client.business.record_sequences.side_effect = conflict
        wizard = self.SeqWizard()
        wizard.ensure_one = lambda: None
        wizard.env = _FakeEnv()
        wizard.document_type_id = types.SimpleNamespace(doc_code_prefix="E45")
        wizard.first_number = 1
        wizard.last_number = 100
        wizard.expires_on = None
        wizard.company_id = types.SimpleNamespace(
            _timbro_integration=lambda: integration,
            _timbro_admin_client=lambda application: admin_client,
        )

        with self.assertRaisesRegex(_ExactUserError, "overlaps.*replaces"):
            wizard.action_record()
        integration._apply_business.assert_not_called()


if __name__ == "__main__":
    unittest.main()
