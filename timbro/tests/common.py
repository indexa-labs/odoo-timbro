import base64
import hashlib
import json
import re
from contextlib import contextmanager
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from ..wizards.timbro_sign_in import callback_uri, new_signing_key

# The SDK's default origin, which Odoo signs in against when no other origin is set.
ISSUER = "https://api.timbro.do"
CONNECT_TOKEN = "connect_token_for_one_business"
TEST_SCOPES = ["invoices:test", "payments:test", "refunds:test"]
# The scope family each webhook event's object belongs to.
EVENT_FAMILIES = {
    "invoice": "invoices",
    "payment": "payments",
    "refund": "refunds",
    "subscription": "subscriptions",
}
LIVE_SCOPES = ["invoices:live", "sequences:live", "payments:live", "refunds:live"]
# An integration the fake already registered and approved for both modes, as if an administrator had signed in.
CLIENT_ID = "MMgKoObJOsPXpTuaWygBdDHuydNtlylR"
PRIVATE_KEY, PUBLIC_JWK = new_signing_key()
WEBHOOK_SECRET = "whsec_" + base64.b64encode(b"odoo-native-webhook-secret-0001").decode()
ISSUER_TAX_ID = "131793916"


def business(*, rnc=ISSUER_TAX_ID, invoices="active", payments="active", requirements=(), unready_types=(), live=None):
    """A Checkout business whose capabilities in test mode have the given statuses.

    Every e-CF type is ready to issue except `unready_types`, such as ("E31",). `live` maps each live
    e-CF type that cannot be issued to its reasons, such as {"E32": ["sequence_missing"]}; None leaves
    live invoicing inactive without saying why, and {} makes it active.
    """

    def capability(status):
        return {
            "requested": True,
            "test": {"status": status},
            "live": {"status": "active" if live == {} else "inactive"},
        }

    return {
        "object": "business",
        "id": "business_00000000000000000000000001",
        "rnc": rnc,
        "legalName": "Colmado Timbro",
        "revision": 1,
        "capabilities": {"invoices": capability(invoices), "payments": capability(payments)},
        "fiscalDetails": {},
        "paymentsProfile": None,
        "invoicing": {
            "test": {
                "status": "available",
                "documentTypes": [
                    {"type": code, "status": "actionRequired", "reasons": ["range_exhausted"], "numbering": None}
                    for code in unready_types
                ],
            },
            "live": {
                "status": "available",
                "documentTypes": [
                    {"type": code, "status": "actionRequired", "reasons": reasons, "numbering": None}
                    for code, reasons in (live or {}).items()
                ],
                "sequences": [],
            },
        },
        "requirements": list(requirements),
        "onboardingUrl": "https://app.timbro.do/onboarding",
    }


def connect_timbro(company, **values):
    """Store a ready test-mode integration without calling Timbro."""
    env = company.env
    values = {
        "client_id": CLIENT_ID,
        "private_key": PRIVATE_KEY,
        "key_id": PUBLIC_JWK["kid"],
        "mode": "test",
        "database_uuid": env["ir.config_parameter"].sudo().get_str("database.uuid"),
        "state": "connected",
        "invoices_status": "active",
        "payments_status": "active",
        **values,
    }
    integration = company._timbro_integration()
    if integration:
        integration.write(values)
    else:
        env["timbro.integration"].sudo().create({"company_id": company.id, **values})


def connect_signed_in(company):
    """Connect `company` with the integration the fake already approved, as Odoo does after a sign-in."""
    return company._timbro_connect(CLIENT_ID, PRIVATE_KEY, PUBLIC_JWK["kid"])


def _b64decode(value):
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _b64int(value):
    return int.from_bytes(_b64decode(value), "big")


class FakeAuthorizationServer:
    """Timbro's authorization server behind `httpx.MockTransport`, so tests run the real sign-in and SDK.

    `approve` stands for the administrator approving one business in Timbro, by its RNC. A sign-in that names an RNC
    can approve only that business, as on Timbro's consent page. The connect token, the registration token, and the
    client registered with them belong to the approved business. Machine tokens are issued
    only for an assertion signed with a registered key; `CLIENT_ID` is registered and approved for both modes from
    the start. Fakes of other Timbro APIs subclass it and send each request to `authorize` first.
    """

    def __init__(self):
        self.codes = {}
        # The RNC of the business each connect and registration token was issued for.
        self.connect_tokens = {CONNECT_TOKEN: ISSUER_TAX_ID}
        self.registration_tokens = {}
        self.clients = {
            CLIENT_ID: {
                "jwks": {"keys": [PUBLIC_JWK]},
                "scopes": [*TEST_SCOPES, *LIVE_SCOPES],
                "metadata": {},
                "rnc": ISSUER_TAX_ID,
            }
        }
        self.access_tokens = {}
        self.verify_signatures = True

    def _client_of(self, request):
        """The registered client whose machine token the request carries, with that token's scopes."""
        client_id, scopes = self.access_tokens.get(
            request.headers.get("authorization", "").removeprefix("Bearer "), (None, [])
        )
        client = self.clients.get(client_id)
        return (client, scopes) if client else (None, [])

    def scopes_of(self, request):
        """The scopes of the request's machine token; none once its client is gone, as Timbro re-reads it."""
        return self._client_of(request)[1]

    def rnc_of(self, request):
        """The RNC of the business the request's machine token acts for, or None without a registered client."""
        client = self._client_of(request)[0]
        return client and client["rnc"]

    def authorized(self, request):
        """None when the request carries a machine token of a registered client, or the refusal Timbro sends."""
        if self.scopes_of(request):
            return None
        return httpx.Response(
            401,
            json={
                "code": "integration_token_invalid",
                "requestId": "request_7nwwgq8r4pcks60hcwx9kdgh",
                "status": 401,
                "title": "Integration token invalid",
                "type": "about:blank",
            },
        )

    def approve(self, authorize_url, rnc=None):
        """The administrator signs in to Timbro and approves a business: the callback URL Timbro sends them back to.

        The business is the one the sign-in names, or else `rnc`, or else the default business.
        """
        query = {name: values[0] for name, values in parse_qs(urlsplit(authorize_url).query).items()}
        assert query["client_id"] == "odoo" and query["code_challenge_method"] == "S256", query
        assert query["scope"] == "integrations:connect" and query["resource"] == f"{ISSUER}/v1", query
        named = query.get("rnc")
        assert named is None or rnc in (None, named), f"Timbro offers only the business with RNC {named}"
        code = f"code_{len(self.codes) + 1}"
        self.codes[code] = {**query, "rnc": named or rnc or ISSUER_TAX_ID}
        return f"{query['redirect_uri']}?{urlencode({'code': code, 'state': query['state'], 'iss': ISSUER})}"

    def authorize(self, request):
        """The authorization server's answer to `request`, or None for any other route."""
        path, method = request.url.path, request.method
        if method == "GET" and path == "/.well-known/oauth-authorization-server":
            return httpx.Response(200, json=self._metadata())
        if method == "POST" and path == "/v1/merchant_auth/oauth2/token":
            return self._token(dict(parse_qs(request.content.decode()).items()))
        if method == "POST" and path == "/v1/integrations/registration-tokens":
            rnc = self.connect_tokens.get(request.headers.get("authorization", "").removeprefix("Bearer "))
            if not rnc:
                return httpx.Response(401, json={"code": "integration_token_invalid"})
            token = f"timbro_irt_{len(self.registration_tokens) + len(self.clients) + 1:043d}"
            self.registration_tokens[token] = rnc
            return httpx.Response(
                201,
                json={
                    "object": "integration_registration_token",
                    "token": token,
                    "expiresAt": "2026-10-16T17:37:57.927Z",
                    "registrationEndpoint": f"{ISSUER}/v1/merchant_auth/oauth2/register",
                    "resource": f"{ISSUER}/v1",
                    "scopes": TEST_SCOPES,
                },
            )
        if method == "POST" and path == "/v1/merchant_auth/oauth2/register":
            return self._register(request)
        return None

    def _metadata(self):
        """The endpoints of a Checkout sandbox's metadata, at the production origins."""
        return {
            "issuer": ISSUER,
            "authorization_endpoint": "https://app.timbro.do/api/merchant/auth/oauth2/authorize",
            "grant_types_supported": [
                "authorization_code",
                "refresh_token",
                "client_credentials",
                "urn:ietf:params:oauth:grant-type:device_code",
            ],
            "token_endpoint_auth_methods_supported": ["none", "private_key_jwt"],
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
            "token_endpoint": f"{ISSUER}/v1/merchant_auth/oauth2/token",
            "revocation_endpoint": f"{ISSUER}/v1/merchant_auth/oauth2/revoke",
            "registration_endpoint": f"{ISSUER}/v1/merchant_auth/oauth2/register",
            "userinfo_endpoint": f"{ISSUER}/v1/merchant_auth/oauth2/userinfo",
            "device_authorization_endpoint": f"{ISSUER}/v1/merchant_auth/device/code",
        }

    def _token(self, form):
        form = {name: values[0] for name, values in form.items()}
        grant = form["grant_type"]
        if grant == "authorization_code":
            query = self.codes.pop(form["code"], None)
            verifier = form.get("code_verifier", "").encode()
            challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier).digest()).rstrip(b"=").decode()
            if not query or query["code_challenge"] != challenge or query["redirect_uri"] != form["redirect_uri"]:
                return httpx.Response(
                    400, json={"error_description": "code verification failed", "error": "invalid_grant"}
                )
            return self._connect_token(query["rnc"])
        assert grant == "client_credentials", form
        return self._machine_token(form)

    def _connect_token(self, rnc):
        token = CONNECT_TOKEN if rnc == ISSUER_TAX_ID else f"connect_token_for_{rnc}"
        self.connect_tokens[token] = rnc
        return httpx.Response(
            200,
            json={
                "access_token": token,
                "expires_in": 3600,
                "expires_at": 1792175577,
                "token_type": "Bearer",
                "scope": "integrations:connect",
            },
        )

    def _machine_token(self, form):
        header_b64, claims_b64, signature_b64 = form["client_assertion"].split(".")
        header, claims = json.loads(_b64decode(header_b64)), json.loads(_b64decode(claims_b64))
        client = self.clients.get(claims["iss"])
        if not client or claims["aud"] != ISSUER or form["resource"] != f"{ISSUER}/v1":
            return httpx.Response(401, json={"error": "invalid_client", "error_description": "unknown client"})
        jwk = next(key for key in client["jwks"]["keys"] if key["kid"] == header["kid"])
        public = rsa.RSAPublicNumbers(e=_b64int(jwk["e"]), n=_b64int(jwk["n"])).public_key()
        if self.verify_signatures:
            public.verify(
                _b64decode(signature_b64),
                f"{header_b64}.{claims_b64}".encode(),
                padding.PKCS1v15(),
                hashes.SHA256(),
            )
        # Timbro grants the requested scopes the client holds, and refuses a request it holds none of.
        scopes = [scope for scope in form["scope"].split() if scope in client["scopes"]]
        if not scopes:
            description = f"The following scopes are invalid: {form['scope']}"
            return httpx.Response(400, json={"error_description": description, "error": "invalid_scope"})
        token = f"machine_token_{len(self.access_tokens) + 1}"
        self.access_tokens[token] = (claims["iss"], scopes)
        return httpx.Response(
            200,
            json={
                "access_token": token,
                "expires_in": 600,
                "expires_at": 1792172578,
                "token_type": "Bearer",
                "scope": " ".join(scopes),
            },
        )

    def _register(self, request):
        token = request.headers.get("authorization", "").removeprefix("Bearer ")
        if token not in self.registration_tokens:
            return httpx.Response(
                401, json={"error": "invalid_token", "error_description": "Invalid initial access token"}
            )
        rnc = self.registration_tokens.pop(token)
        metadata = json.loads(request.content)
        client_id = f"MMgKoObJOsPXpTuaWygBdDHuydNtl{len(self.clients) + 1:03d}"
        self.clients[client_id] = {
            "jwks": metadata["jwks"],
            "scopes": list(TEST_SCOPES),
            "metadata": metadata,
            "rnc": rnc,
        }
        return httpx.Response(
            201,
            json={
                "client_id": client_id,
                "scope": "openid offline_access business business:certification:write invoices:test:read "
                "invoices:test:write invoices:live:read invoices:live:write",
                "client_id_issued_at": 1792171977,
                "client_name": metadata["client_name"],
                "jwks": metadata["jwks"],
                "software_id": metadata["software_id"],
                "software_version": metadata["software_version"],
                "redirect_uris": [],
                "token_endpoint_auth_method": "private_key_jwt",
                "grant_types": ["client_credentials"],
                "application_type": "web",
                "disabled": False,
                "dpop_bound_access_tokens": False,
                "reference_id": "5c2134ec-218e-4d01-aedd-69f86acb5982",
                "resources": [f"{ISSUER}/mcp", f"{ISSUER}/v1"],
            },
        )


class FakeTimbro(FakeAuthorizationServer):
    """The business, webhook, and sign-in endpoints of the Timbro API behind `httpx.MockTransport`.

    `GET /v1/business` answers the entry of `businesses` for the RNC the client acts for, and `business` for any
    other client. Add-ons that call more of the API subclass it and answer their own routes before delegating here.
    """

    def __init__(self):
        super().__init__()
        self.business = business()
        self.businesses = {}
        self.webhook_endpoints = {}
        self.business_reads = []

    def __call__(self, request):
        answer = self.authorize(request)
        if answer is not None:
            return answer
        path, method = request.url.path, request.method
        if path.startswith(("/v1/business", "/v1/webhook-endpoints")) and (refused := self.authorized(request)):
            return refused
        if method == "GET" and path == "/v1/business":
            self.business_reads.append(request.headers["authorization"])
            return httpx.Response(200, json=self.businesses.get(self.rnc_of(request), self.business))
        if method == "POST" and path == "/v1/webhook-endpoints":
            scopes = self.scopes_of(request)
            families = {scope.split(":")[0] for scope in scopes}
            for index, event in enumerate(json.loads(request.content)["enabledEvents"]):
                if EVENT_FAMILIES[event.split(".")[0]] not in families:
                    return httpx.Response(
                        403,
                        json={
                            "code": "operation_not_permitted",
                            "title": "Operation not permitted",
                            "pointer": f"/enabledEvents/{index}",
                        },
                    )
            endpoint = {
                "id": f"we_{len(self.webhook_endpoints) + 1:026d}",
                "object": "webhook_endpoint",
                **json.loads(request.content),
                "status": "active",
                "secretCreatedAt": "2026-10-01T12:00:00Z",
                "previousSecretExpiresAt": None,
                "createdAt": "2026-10-01T12:00:00Z",
                "secret": WEBHOOK_SECRET,
            }
            self.webhook_endpoints[endpoint["id"]] = endpoint
            return httpx.Response(201, json=endpoint)
        match = re.fullmatch(r"/v1/webhook-endpoints/([^/]+)", path)
        if method == "DELETE" and match and self.webhook_endpoints.pop(match[1], None):
            return httpx.Response(204)
        raise AssertionError(f"unexpected Timbro call {method} {path}")


def sign_in(company, timbro, rnc=None):
    """Connect `company` the way an administrator does: start in Settings, approve its business in Timbro, come back.

    A company without an RNC names no business, so the administrator approves the one with `rnc`.

    Odoo is served at a public HTTPS address unless it already has one Timbro accepts as a callback.
    """
    if not callback_uri(company.get_base_url()):
        company.env["ir.config_parameter"].sudo().set_str("web.base.url", "https://erp.example.com")
    action = company.env["timbro.sign.in"]._start(company)
    callback = urlsplit(timbro.approve(action["url"], rnc))
    query = {name: values[0] for name, values in parse_qs(callback.query).items()}
    company.env["timbro.sign.in"]._from_state(query["state"])._complete_authorization(
        code=query["code"], issuer=query["iss"], error=None
    )
    return company._timbro_integration()


def invoice_event(
    event_type,
    invoice_id,
    *,
    id="event_0123456789abcdefghjkmnp1",
    integration_id="22222222-2222-4222-8222-222222222222",
    delivery_id=None,
):
    """Build a unified snake_case Standard Webhooks invoice event envelope."""
    data = {"id": invoice_id, "object": "invoice", "integrationId": integration_id}
    if delivery_id is not None:
        data["deliveryId"] = delivery_id
    return {
        "id": id,
        "type": event_type,
        "apiVersion": "2026-10-01",
        "occurredAt": "2026-12-20T20:23:00Z",
        "data": data,
    }


def refusal(status, code="invalid_request"):
    """A Timbro Problem response that refuses a whole request."""
    return httpx.Response(
        status,
        json={
            "code": code,
            "title": "Refused",
            "errors": [{"path": "/x", "code": "invalid", "message": "x"}],
        },
    )


@contextmanager
def routed_to(timbro):
    """Route every call the Timbro SDK makes in the block to `timbro`."""
    client = httpx.Client(transport=httpx.MockTransport(timbro))
    with (
        patch("odoo.addons.timbro.models.client.shared_http_client", return_value=client),
        patch("timbro_sdk._integration._STATES", {}),
    ):
        yield timbro


@contextmanager
def fake_timbro():
    """Route every Timbro SDK call in the block to a new `FakeTimbro`."""
    with routed_to(FakeTimbro()) as timbro:
        yield timbro


def timbro_company(env, name="Colmado Timbro", vat=ISSUER_TAX_ID, country_code="DO"):
    """Create a company with an RNC and peso currency, and return its env and the company.

    A company in the Dominican Republic gets the country's fiscal behavior from the installed localization
    add-ons; pass `country_code=False` for one that stays out of it.
    """
    env.ref("base.DOP").active = True
    company = env["res.company"].create(
        {
            "name": name,
            "country_id": env.ref(f"base.{country_code.lower()}").id if country_code else False,
            "currency_id": env.ref("base.DOP").id,
            "vat": vat,
        }
    )
    env.user.company_ids |= company
    env = env(context=dict(env.context, allowed_company_ids=company.ids))
    return env, company.with_env(env)
