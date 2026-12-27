# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Pure-Python contract tests for the unified `timbro-sdk` and Stage 3 `/v1` wire migration."""

from __future__ import annotations

import ast
import base64
import json
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock

from timbro_sdk import (
    WEBHOOK_EVENT_TYPES,
    InvalidRequestError,
    Timbro,
    TimbroAdmin,
)
from timbro_sdk.testing import sign_webhook
from timbro_sdk.webhooks import verify

ROOT = Path(__file__).parents[1]
WEBHOOK_SECRET = "whsec_" + base64.b64encode(b"odoo-stage3-contract-secret-0001").decode()


def _pkg(name: str) -> types.ModuleType:
    mod = types.ModuleType(name)
    mod.__path__ = []
    return mod


def _install_minimal_odoo_stubs():
    """Install tiny `odoo` module stubs so addon model helpers can be imported without Odoo."""
    saved = {name: sys.modules[name] for name in list(sys.modules) if name == "odoo" or name.startswith("odoo.")}

    class FakeModel:
        _inherit = ""
        _name = ""

    class FakeEnv:
        lang = "en_US"

        def _(self, text, **kwargs):
            return text % kwargs if kwargs else text

        def __getitem__(self, model_name):
            if model_name == "account.move":
                return _FakeInvoices()
            raise KeyError(model_name)

    class FakeRecordSet(FakeModel):
        def ensure_one(self):
            return self

    odoo = _pkg("odoo")
    odoo.api = types.SimpleNamespace(
        model=lambda fn: fn,
        depends=lambda *args: lambda fn: fn,
        model_create_multi=lambda fn: fn,
        onchange=lambda *args: lambda fn: fn,
        ondelete=lambda **kwargs: lambda fn: fn,
        depends_context=lambda *args: lambda fn: fn,
    )

    class _DatetimeField:
        def __call__(self, *a, **k):
            return None

        now = staticmethod(lambda: None)
        to_string = staticmethod(lambda v: str(v))

    odoo.fields = types.SimpleNamespace(
        Selection=lambda *a, **k: None,
        Char=lambda *a, **k: None,
        Text=lambda *a, **k: None,
        Boolean=lambda *a, **k: None,
        Integer=lambda *a, **k: None,
        Datetime=_DatetimeField(),
        Date=types.SimpleNamespace(to_date=lambda v: v, to_string=lambda v: str(v)),
        Json=lambda *a, **k: None,
        Html=lambda *a, **k: None,
        Many2one=lambda *a, **k: None,
        One2many=lambda *a, **k: None,
        Domain=MagicMock(),
    )
    odoo.models = types.SimpleNamespace(
        Model=FakeRecordSet,
        TransientModel=FakeRecordSet,
        BaseModel=FakeRecordSet,
        Constraint=lambda *a, **k: None,
        Index=lambda *a, **k: None,
    )
    odoo.exceptions = types.SimpleNamespace(
        AccessError=PermissionError,
        UserError=ValueError,
        ValidationError=ValueError,
        LockError=RuntimeError,
    )
    odoo.tools = _pkg("odoo.tools")
    odoo.tools.config = {}
    odoo.tools.format_date = lambda env, d: str(d)
    odoo.tools.safe_eval = types.SimpleNamespace(safe_eval=lambda s: {})
    odoo.tools.urls = types.SimpleNamespace(urljoin=lambda base, path: base.rstrip("/") + "/" + path.lstrip("/"))
    odoo.tools.translate = types.SimpleNamespace(
        get_translated_module=lambda frame: "timbro",
        get_translation=lambda module, lang, template, params: template % params if params else template,
    )
    odoo.modules = types.SimpleNamespace(
        Manifest=types.SimpleNamespace(for_addon=lambda name: types.SimpleNamespace(version="20.0.1.0.0"))
    )
    odoo.addons = _pkg("odoo.addons")
    odoo.addons.payment = _pkg("odoo.addons.payment")
    odoo.addons.payment.utils = types.SimpleNamespace(extract_url_params=lambda url: {})
    odoo.addons.timbro = _pkg("odoo.addons.timbro")
    odoo.addons.timbro.models = _pkg("odoo.addons.timbro.models")
    odoo.addons.timbro.models.client = types.SimpleNamespace(
        error_text=lambda e, env: str(e),
        TimbroRefusal=lambda code, msg, **kw: ValueError(code),
        localized_text=lambda env, module, t, p: t,
    )
    odoo.addons.timbro.tests = _pkg("odoo.addons.timbro.tests")
    odoo.addons.l10n_do_fiscal = _pkg("odoo.addons.l10n_do_fiscal")
    odoo.addons.l10n_do_fiscal.models = _pkg("odoo.addons.l10n_do_fiscal.models")
    odoo.addons.l10n_do_fiscal.models.res_company = types.SimpleNamespace(INCOME_TYPES=[], SETUP_STATES=[])
    odoo.addons.l10n_do_timbro = _pkg("odoo.addons.l10n_do_timbro")
    odoo.addons.l10n_do_timbro.models = _pkg("odoo.addons.l10n_do_timbro.models")
    odoo.addons.l10n_do_timbro.models.projection = types.SimpleNamespace(
        ACCEPTED_INVOICE_STATUSES=frozenset({"accepted", "accepted_with_findings"})
    )
    odoo.addons.l10n_do_timbro.models.client = types.SimpleNamespace(APPLICATION="odoo-l10n_do_timbro/20.0")
    odoo.addons.l10n_do_timbro.mapping = _pkg("odoo.addons.l10n_do_timbro.mapping")
    odoo.addons.l10n_do_timbro.mapping.errors = types.SimpleNamespace(_lt=lambda s, **kw: s)
    odoo.addons.payment_timbro = _pkg("odoo.addons.payment_timbro")
    odoo.addons.payment_timbro.controllers = _pkg("odoo.addons.payment_timbro.controllers")
    odoo.addons.payment_timbro.controllers.main = types.SimpleNamespace(RETURN_ROUTE="/payment/timbro/return")
    odoo.addons.payment_timbro.utils = _load_addon_module(
        ROOT / "payment_timbro" / "utils.py",
        "odoo.addons.payment_timbro.utils",
        package="odoo.addons.payment_timbro",
    )
    odoo.addons.pos_timbro = _pkg("odoo.addons.pos_timbro")
    odoo.addons.pos_timbro.models = _pkg("odoo.addons.pos_timbro.models")

    modules = {
        "odoo": odoo,
        "odoo.api": odoo.api,
        "odoo.fields": odoo.fields,
        "odoo.models": odoo.models,
        "odoo.exceptions": odoo.exceptions,
        "odoo.modules": odoo.modules,
        "odoo.tools": odoo.tools,
        "odoo.tools.safe_eval": odoo.tools.safe_eval,
        "odoo.tools.urls": odoo.tools.urls,
        "odoo.tools.translate": odoo.tools.translate,
        "odoo.addons": odoo.addons,
        "odoo.addons.payment": odoo.addons.payment,
        "odoo.addons.payment.utils": odoo.addons.payment.utils,
        "odoo.addons.timbro": odoo.addons.timbro,
        "odoo.addons.timbro.models": odoo.addons.timbro.models,
        "odoo.addons.timbro.models.client": odoo.addons.timbro.models.client,
        "odoo.addons.timbro.tests": odoo.addons.timbro.tests,
        "odoo.addons.l10n_do_fiscal": odoo.addons.l10n_do_fiscal,
        "odoo.addons.l10n_do_fiscal.models": odoo.addons.l10n_do_fiscal.models,
        "odoo.addons.l10n_do_fiscal.models.res_company": odoo.addons.l10n_do_fiscal.models.res_company,
        "odoo.addons.l10n_do_timbro": odoo.addons.l10n_do_timbro,
        "odoo.addons.l10n_do_timbro.models": odoo.addons.l10n_do_timbro.models,
        "odoo.addons.l10n_do_timbro.models.projection": odoo.addons.l10n_do_timbro.models.projection,
        "odoo.addons.l10n_do_timbro.models.client": odoo.addons.l10n_do_timbro.models.client,
        "odoo.addons.l10n_do_timbro.mapping": odoo.addons.l10n_do_timbro.mapping,
        "odoo.addons.l10n_do_timbro.mapping.errors": odoo.addons.l10n_do_timbro.mapping.errors,
        "odoo.addons.payment_timbro": odoo.addons.payment_timbro,
        "odoo.addons.payment_timbro.controllers": odoo.addons.payment_timbro.controllers,
        "odoo.addons.payment_timbro.controllers.main": odoo.addons.payment_timbro.controllers.main,
        "odoo.addons.payment_timbro.utils": odoo.addons.payment_timbro.utils,
        "odoo.addons.pos_timbro": odoo.addons.pos_timbro,
        "odoo.addons.pos_timbro.models": odoo.addons.pos_timbro.models,
    }
    sys.modules.update(modules)
    return saved, FakeEnv()


def _restore_modules(saved):
    for name in list(sys.modules):
        if name == "odoo" or name.startswith("odoo."):
            del sys.modules[name]
    sys.modules.update(saved)


class _FakeCurrency:
    name = "DOP"
    decimal_places = 2

    def __eq__(self, other):
        return isinstance(other, _FakeCurrency) and self.name == other.name

    def round(self, amount):
        return round(amount, self.decimal_places)

    def compare_amounts(self, first, second):
        delta = self.round(first) - self.round(second)
        return (delta > 0) - (delta < 0)


class _FakeInvoices(list):
    def mapped(self, name):
        return [getattr(item, name) for item in self]

    def filtered(self, predicate):
        return _FakeInvoices([item for item in self if predicate(item)])

    def __eq__(self, other):
        if isinstance(other, list):
            return super().__eq__(other)
        return len(self) == 1 and self[0] == other

    def __contains__(self, item):
        if isinstance(item, list):
            return len(item) == 1 and super().__contains__(item[0])
        return super().__contains__(item)

    def browse(self):
        return _FakeInvoices()

    def __getattr__(self, name):
        if len(self) == 1:
            return getattr(self[0], name)
        raise AttributeError(name)


class _FakeRecords(list):
    def __sub__(self, other):
        if isinstance(other, list):
            return _FakeRecords([item for item in self if item not in other])
        return _FakeRecords([item for item in self if item is not other])

    def filtered(self, predicate):
        return _FakeRecords([item for item in self if predicate(item)])

    @property
    def invoice_ids(self):
        notes = []
        for item in self:
            notes.extend(item.invoice_ids)
        return _FakeInvoices(notes)


class _FakeInvoice:
    def __init__(
        self,
        *,
        amount_total,
        amount_tax,
        timbro_invoice_id="inv_1",
        status="accepted",
        move_type="out_invoice",
        state="posted",
        reversed_entry_id=None,
        tax_lines=None,
    ):
        self.amount_total = amount_total
        self.amount_tax = amount_tax
        self.timbro_invoice_id = timbro_invoice_id
        self.timbro_invoice_status = status
        self.move_type = move_type
        self.state = state
        self.currency_id = _FakeCurrency()
        self.reversed_entry_id = reversed_entry_id
        self.direction_sign = 1 if move_type == "out_refund" else -1
        if tax_lines is not None:
            self.line_ids = _FakeRecords(tax_lines)
        elif amount_tax:
            tax = types.SimpleNamespace(l10n_do_tax_classification="itbis_18")
            self.line_ids = _FakeRecords(
                [
                    types.SimpleNamespace(
                        display_type="tax", tax_line_id=tax, amount_currency=self.direction_sign * amount_tax
                    )
                ]
            )
        else:
            self.line_ids = _FakeRecords()


def _FakeTx(cls, **attrs):
    """Minimal stand-in instantiating a `PaymentTransaction` subclass so `super()` works."""
    tx = cls()
    tx.provider_code = "timbro"
    tx.currency_id = _FakeCurrency()
    tx.invoice_ids = _FakeInvoices()
    tx.child_transaction_ids = _FakeRecords()
    tx.source_transaction_id = None
    tx.operation = "online_redirect"
    tx.provider_reference = "payment_00000000000000000000000001"
    tx.reference = "TX-1"
    tx.amount = 118.0
    tx.state = "draft"
    tx.state_message = None
    tx.provider_id = types.SimpleNamespace(get_base_url=lambda: "https://erp.example.com")
    tx.company_id = None
    tx.env = None
    tx._done = False
    tx._canceled = False
    tx._pending = False
    tx.with_context = lambda **_kwargs: tx
    tx._set_done = lambda: setattr(tx, "_done", True)
    tx._set_canceled = lambda: setattr(tx, "_canceled", True)
    tx._set_pending = lambda state_message=None: (
        setattr(tx, "_pending", True),
        setattr(tx, "state_message", state_message),
    )
    tx._set_error = lambda message: (setattr(tx, "state", "error"), setattr(tx, "state_message", message))
    for key, value in attrs.items():
        setattr(tx, key, value)
    return tx


def _load_addon_module(path: Path, name: str, *, package: str | None = None, extra_globals=None):
    source = path.read_text("utf-8")
    mod = types.ModuleType(name)
    mod.__file__ = str(path)
    if package:
        mod.__package__ = package
    if extra_globals:
        mod.__dict__.update(extra_globals)
    exec(compile(source, str(path), "exec"), mod.__dict__)  # noqa: S102
    return mod


class Stage3ContractTests(unittest.TestCase):
    def test_unified_sdk_pin_in_requirements_and_manifests(self):
        req = (ROOT / "requirements.txt").read_text("utf-8")
        self.assertIn("timbro-sdk[integration]>=0.2.0,<0.3", req)
        self.assertNotIn("timbro-invoices", req)
        self.assertNotIn("timbro-payments", req)
        for addon in ("timbro", "l10n_do_timbro", "payment_timbro"):
            manifest = ast.literal_eval((ROOT / addon / "__manifest__.py").read_text("utf-8"))
            deps = manifest["external_dependencies"]["python"]
            self.assertIn("timbro-sdk[integration]>=0.2.0,<0.3", deps, addon)
            self.assertFalse(any("timbro-invoices" in d or "timbro-payments" in d for d in deps), addon)

    def test_invoice_events_are_snake_case_and_verified_by_timbro_sdk(self):
        saved, _env = _install_minimal_odoo_stubs()
        try:
            company_mod = _load_addon_module(
                ROOT / "l10n_do_timbro" / "models" / "company.py",
                "odoo.addons.l10n_do_timbro.models.company",
                package="odoo.addons.l10n_do_timbro.models",
            )
            sys.modules["odoo.addons.timbro.models.client"] = _load_addon_module(
                ROOT / "timbro" / "models" / "client.py",
                "odoo.addons.timbro.models.client",
                package="odoo.addons.timbro.models",
            )
            integration_mod = _load_addon_module(
                ROOT / "timbro" / "models" / "timbro_integration.py",
                "odoo.addons.timbro.models.timbro_integration",
                package="odoo.addons.timbro.models",
            )
            sys.modules["odoo.addons.timbro.wizards"] = _pkg("odoo.addons.timbro.wizards")
            sys.modules["odoo.addons.timbro.wizards.timbro_sign_in"] = types.SimpleNamespace(
                callback_uri=lambda url: url,
                new_signing_key=lambda: ("k", {"kid": "kid-1"}),
            )
            common_mod = _load_addon_module(
                ROOT / "timbro" / "tests" / "common.py",
                "odoo.addons.timbro.tests.common",
                package="odoo.addons.timbro.tests",
            )
        finally:
            _restore_modules(saved)

        expected = [
            "invoice.accepted",
            "invoice.rejected",
            "invoice.operator_required",
            "invoice.ready",
            "invoice.delivery_sent",
            "invoice.delivery_failed",
        ]
        self.assertEqual(company_mod.INVOICE_EVENTS, expected)
        self.assertTrue(set(expected).issubset(WEBHOOK_EVENT_TYPES))
        self.assertIn("refund.invoice_attached", WEBHOOK_EVENT_TYPES)
        self.assertIn("subscription.activated", WEBHOOK_EVENT_TYPES)
        self.assertIn("subscription.canceled", WEBHOOK_EVENT_TYPES)
        self.assertIn("subscription.status_changed", WEBHOOK_EVENT_TYPES)
        self.assertEqual(integration_mod.EVENT_FAMILIES["subscription"], "subscriptions")
        for event_type in expected:
            event = common_mod.invoice_event(
                event_type,
                "11111111-1111-4111-8111-111111111111",
                delivery_id="33333333-3333-4333-8333-333333333333" if "delivery_" in event_type else None,
            )
            body = json.dumps(event).encode()
            headers = sign_webhook(body, WEBHOOK_SECRET, webhook_id=event["id"])
            verified = verify(body=body, headers=headers, secret=WEBHOOK_SECRET)
            self.assertEqual(verified["type"], event_type)
            self.assertEqual(verified["data"]["object"], "invoice")

        # timbro-sdk >= 0.2.0 rejects malformed known events with default verify() (no explicit event_shapes).
        from timbro_sdk.webhooks import WebhookVerificationError

        malformed = {
            "id": "evt_malformed_1",
            "type": "invoice.accepted",
            "apiVersion": "2026-01-01",
            "createdAt": "2026-12-27T00:00:00Z",
            "data": {"object": "invoice"},
        }
        malformed_body = json.dumps(malformed).encode()
        malformed_headers = sign_webhook(malformed_body, WEBHOOK_SECRET, webhook_id=malformed["id"])
        with self.assertRaises(WebhookVerificationError):
            verify(body=malformed_body, headers=malformed_headers, secret=WEBHOOK_SECRET)

    def test_payment_and_invoicing_stage3_request_shapes_and_partial_refund_tax_amount(self):
        saved, env = _install_minimal_odoo_stubs()
        try:
            sys.modules["odoo.addons.timbro.models"].client = sys.modules["odoo.addons.timbro.models.client"]
            sys.modules["odoo.addons.payment_timbro"].controllers = sys.modules[
                "odoo.addons.payment_timbro.controllers"
            ]
            pt_mod = _load_addon_module(
                ROOT / "payment_timbro" / "models" / "payment_transaction.py",
                "odoo.addons.payment_timbro.models.payment_transaction",
                package="odoo.addons.payment_timbro.models",
            )
            BasePT = pt_mod.PaymentTransaction

            # Amount sale with reference and tax
            inv = _FakeInvoice(amount_total=118.0, amount_tax=18.0)
            source = _FakeTx(BasePT, env=env, reference="ORDER-1", amount=118.0, invoice_ids=_FakeInvoices([inv]))
            req = source._timbro_payment_request(return_url="https://erp.example.com/return")
            self.assertEqual(req["reference"], "ORDER-1")
            self.assertNotIn("paymentReference", req)
            self.assertEqual(
                req["sale"],
                {
                    "kind": "amount",
                    "amount": {"currency": "DOP", "value": "118.00"},
                    "description": "ORDER-1",
                    "tax": {"includedAmount": "18.00"},
                },
            )

            # nextAction.url replaces checkout.url
            client = MagicMock()
            client.__enter__.return_value = client
            client.payments.create.return_value = {
                "id": "payment_00000000000000000000000009",
                "nextAction": {
                    "kind": "redirect_to_url",
                    "url": "https://checkout.timbro.do/pay/9",
                    "expiresAt": "2026-12-20T20:20:00Z",
                },
            }
            source.company_id = types.SimpleNamespace(_timbro_checkout_client=lambda: client)
            render = source._get_specific_rendering_values({})
            self.assertEqual(render["api_url"], "https://checkout.timbro.do/pay/9")

            # Authorized manual-capture hold stays pending rather than done
            source._apply_updates(
                {
                    "id": "payment_00000000000000000000000009",
                    "status": "authorized",
                    "hold": {"status": "held"},
                }
            )
            self.assertTrue(source._pending)
            self.assertFalse(source._done)

            # Partial refund without a credit note or balance completion fails closed instead of estimating tax
            partial = _FakeTx(
                BasePT,
                env=env,
                operation="refund",
                reference="REFUND-PARTIAL-1",
                amount=-59.0,
                source_transaction_id=source,
            )
            with self.assertRaises(ValueError):
                partial._timbro_refund_request()

            # Full refund omits taxAmount
            full = _FakeTx(
                BasePT,
                env=env,
                operation="refund",
                reference="REFUND-FULL-1",
                amount=-118.0,
                source_transaction_id=source,
            )
            self.assertNotIn("taxAmount", full._timbro_refund_request())

            # payment_timbro_invoicing uses sale.kind = "invoice" and exact credit-note note.amount_tax
            pti_mod = _load_addon_module(
                ROOT / "payment_timbro_invoicing" / "models" / "payment_transaction.py",
                "odoo.addons.payment_timbro_invoicing.models.payment_transaction",
                package="odoo.addons.payment_timbro_invoicing.models",
            )

            class SubPT(pti_mod.PaymentTransaction, BasePT):
                pass

            collected = _FakeTx(SubPT, env=env, reference="INV-1", amount=118.0, invoice_ids=_FakeInvoices([inv]))
            self.assertEqual(
                collected._timbro_collection_terms(),
                {
                    "sale": {"kind": "invoice", "invoiceId": "inv_1"},
                    "invoicing": {"mode": "existing", "invoiceId": "inv_1"},
                },
            )
            note = _FakeInvoice(
                amount_total=59.0,
                amount_tax=9.25,
                timbro_invoice_id="note_1",
                move_type="out_refund",
                reversed_entry_id=_FakeInvoices([inv]),
            )
            partial_with_note = _FakeTx(
                SubPT,
                env=env,
                operation="refund",
                reference="REFUND-NOTE-1",
                amount=-59.0,
                source_transaction_id=collected,
                invoice_ids=_FakeInvoices([note]),
            )
            self.assertEqual(
                partial_with_note._timbro_refund_request()["taxAmount"],
                {"currency": "DOP", "value": "9.25"},
            )

            # Uninvoiced partial refund with explicit zero tax sends explicit 0.00 taxAmount
            uninvoiced = _FakeTx(
                BasePT,
                env=env,
                reference="LINK-1",
                amount=118.0,
                provider_reference="payment_link_1",
                invoice_ids=_FakeInvoices([]),
            )
            partial_uninvoiced = _FakeTx(
                BasePT,
                env=env,
                operation="refund",
                reference="REFUND-LINK-1",
                amount=-59.0,
                source_transaction_id=uninvoiced,
            )
            tax_client = MagicMock()
            tax_client.refunds.list.return_value = []
            tax_client.payments.retrieve.return_value = {"id": "payment_link_1", "tax": {"includedAmount": "18.00"}}
            with self.assertRaises(ValueError):
                partial_uninvoiced._timbro_refund_request(client=tax_client)
            tax_client.payments.retrieve.assert_called_once_with("payment_link_1")

            tax_client.payments.retrieve.reset_mock()
            tax_client.payments.retrieve.return_value = {"id": "payment_link_1", "tax": {"includedAmount": "0.00"}}
            self.assertEqual(
                partial_uninvoiced._timbro_refund_request(client=tax_client)["taxAmount"],
                {"currency": "DOP", "value": "0.00"},
            )

            # Without client or without payment.tax, fail closed instead of omitting taxAmount
            with self.assertRaises(ValueError):
                partial_uninvoiced._timbro_refund_request()
            tax_client.payments.retrieve.return_value = {"id": "payment_link_1"}
            with self.assertRaises(ValueError):
                partial_uninvoiced._timbro_refund_request(client=tax_client)
        finally:
            _restore_modules(saved)

    def test_pos_timbro_partial_refund_and_next_action_projection(self):
        saved, env = _install_minimal_odoo_stubs()
        try:
            sys.modules["odoo.addons.payment_timbro.utils"] = _load_addon_module(
                ROOT / "payment_timbro" / "utils.py",
                "odoo.addons.payment_timbro.utils",
                package="odoo.addons.payment_timbro",
            )
            sys.modules["odoo.addons.pos_timbro.models.checkout_client"] = _load_addon_module(
                ROOT / "pos_timbro" / "models" / "checkout_client.py",
                "odoo.addons.pos_timbro.models.checkout_client",
                package="odoo.addons.pos_timbro.models",
            )
            pos_mod = _load_addon_module(
                ROOT / "pos_timbro" / "models" / "pos_payment_method.py",
                "odoo.addons.pos_timbro.models.pos_payment_method",
                package="odoo.addons.pos_timbro.models",
            )
            projection = pos_mod.PosPaymentMethod._timbro_payment_projection(
                pos_mod.PosPaymentMethod(),
                {
                    "id": "payment_1",
                    "status": "authorized",
                    "nextAction": {"kind": "redirect_to_url", "url": "https://checkout.timbro.do/qr/1"},
                    "hold": {"status": "held"},
                    "split": None,
                    "lastDecline": None,
                },
            )
            self.assertEqual(projection["url"], "https://checkout.timbro.do/qr/1")
            self.assertEqual(projection["hold"], {"status": "held"})
            self.assertNotIn("split", projection)

            # Exercise create_timbro_refund partial refund taxAmount
            captured = []

            class _FakeLines(list):
                def __getitem__(self, item):
                    result = super().__getitem__(item)
                    return _FakeLines(result) if isinstance(item, slice) else result

                def filtered_domain(self, domain):
                    for field, op, value in domain:
                        if field == "uuid" and op == "=":
                            return _FakeLines([item for item in self if item.uuid == value])
                        if field == "amount" and op == "<":
                            return _FakeLines([item for item in self if item.amount < value])
                        if field == "amount" and op == ">=":
                            return _FakeLines([item for item in self if item.amount >= value])
                    return self

                def mapped(self, name):
                    return [getattr(item, name) for item in self]

                @property
                def amount(self):
                    return self[0].amount

                @property
                def transaction_id(self):
                    return self[0].transaction_id

            refund_line = types.SimpleNamespace(uuid="ret-1", amount=-59.0, transaction_id=False)
            sale_line = types.SimpleNamespace(uuid="sale-1", amount=118.0, transaction_id="payment_sale_1")
            order = types.SimpleNamespace(
                amount_total=-59.0,
                amount_tax=-9.15,
                payment_ids=_FakeLines([refund_line]),
                refunded_order_id=types.SimpleNamespace(payment_ids=_FakeLines([sale_line])),
            )
            fake_env = MagicMock()
            fake_env._ = env._
            fake_env.__getitem__.return_value.search.return_value = order

            method = pos_mod.PosPaymentMethod()
            method.env = fake_env
            method.id = 1
            method.ids = [1]
            method.company_id = types.SimpleNamespace(id=1, currency_id=_FakeCurrency())
            method._timbro_checkout_check_access = lambda: None
            method._timbro_checkout = lambda op: (
                captured.append(
                    op(
                        types.SimpleNamespace(
                            refunds=types.SimpleNamespace(
                                create=lambda r: {"id": "r1", "status": "processing", "request": r}
                            )
                        )
                    )
                )
                or captured[-1]
            )
            method.create_timbro_refund("order-uuid", "ret-1")
            self.assertEqual(
                captured[0]["request"]["taxAmount"],
                {"currency": "DOP", "value": "9.15"},
            )
        finally:
            _restore_modules(saved)

    def test_invoice_projection_preserves_collection_summary(self):
        saved, _env = _install_minimal_odoo_stubs()
        try:
            proj_mod = _load_addon_module(
                ROOT / "l10n_do_timbro" / "models" / "projection.py",
                "odoo.addons.l10n_do_timbro.models.projection",
                package="odoo.addons.l10n_do_timbro.models",
            )
            collection = {
                "invoiced": {"currency": "DOP", "value": "118.00"},
                "collected": {"currency": "DOP", "value": "59.00"},
                "reserved": {"currency": "DOP", "value": "0.00"},
                "available": {"currency": "DOP", "value": "59.00"},
                "status": "partial",
            }
            result = proj_mod.normalize_projection(
                {
                    "id": "inv_1",
                    "status": "accepted",
                    "type": "E32",
                    "invoiceReference": "ref-1",
                    "acceptedAt": "2026-12-20T20:00:00Z",
                    "source": {"id": "s1", "version": "v1", "contentSha256": "a" * 64},
                    "fiscalIdentity": {"type": "E32", "eNcf": "E320000000001", "signature": None},
                    "files": {
                        "xml": {"status": "ready", "sha256": "b" * 64},
                        "pdf": {"status": "ready", "pdfSha256": "c" * 64},
                    },
                    "diagnostics": [],
                    "collection": collection,
                }
            )
            self.assertEqual(result["collection"], collection)
        finally:
            _restore_modules(saved)

    def test_client_describe_error_uses_sdk_errors_attribute_and_admin_client_exists(self):
        saved, env = _install_minimal_odoo_stubs()
        try:
            client_mod = _load_addon_module(
                ROOT / "timbro" / "models" / "client.py",
                "odoo.addons.timbro.models.client",
                package="odoo.addons.timbro.models",
            )
            self.assertTrue(issubclass(client_mod.TimbroClient, Timbro))
            self.assertTrue(issubclass(client_mod.TimbroAdminClient, TimbroAdmin))
            err = InvalidRequestError(
                "Bad field",
                code="invalid_request",
                status=422,
                title="Invalid",
                errors=({"path": "/sale/amount", "code": "invalid", "message": "bad"},),
            )
            message, _action = client_mod.describe_error(err, env)
            self.assertIn("/sale/amount", message)
        finally:
            _restore_modules(saved)
