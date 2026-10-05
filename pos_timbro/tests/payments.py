"""Real Timbro Payments clients whose HTTP calls an in-process handler answers."""

import httpx

from ..models.checkout_client import payments_client

TEST_KEY = "sk_test_odoo_native"


def set_payments_key(company, key=TEST_KEY):
    company.env["pos_timbro.payments_key"].sudo().create({"company_id": company.id, "secret": key})


def mock_client(handler):
    """Replace a model's `_client` so each unit of work gets a fresh client on `handler`."""

    def build(*_args):
        transport = httpx.MockTransport(handler)
        return payments_client(TEST_KEY, "https://api.timbro.example", http_client=httpx.Client(transport=transport))

    return build


def routes(**answers):
    """Answer each `METHOD /path` key with a JSON body, an httpx.Response, or a callable."""
    calls = []

    def handler(request):
        key = f"{request.method} {request.url.path}"
        calls.append((key, request))
        answer = answers.get(key) or answers.get(request.method)
        if answer is None:
            raise AssertionError(f"unexpected Timbro call {key}")
        if callable(answer):
            answer = answer(request)
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    handler.calls = calls
    return handler
