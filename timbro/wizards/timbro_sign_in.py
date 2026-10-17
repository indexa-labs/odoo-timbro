# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import base64
import hashlib
import json
import logging
import secrets
from datetime import timedelta
from urllib.parse import urlencode, urlsplit

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from odoo import api, fields, models
from odoo.exceptions import UserError

from ..models import client

# The public client Timbro registers for every Odoo installation, and the one scope its sign-in grants.
CLIENT_ID = "odoo"
CONNECT_SCOPE = "integrations:connect"
CALLBACK_PATH = "/timbro/oauth/callback"
SETTINGS_PATH = "/odoo/action-account.action_account_config"
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
# Timbro accepts a callback on any HTTPS host, or an RFC 8252 loopback address on any port.
LOOPBACK_HOSTS = ("127.0.0.1", "::1")
SIGN_IN_LIFETIME = timedelta(minutes=10)
# RFC 8628 §3.2 and §3.5: the polling interval when Timbro names none, and the step a slow_down adds to it.
DEVICE_INTERVAL = 5
_logger = logging.getLogger(__name__)


def _b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _origin(url):
    parts = urlsplit(url or "")
    return f"{parts.scheme}://{parts.netloc}" if parts.scheme and parts.netloc else None


def callback_uri(base_url):
    """Where Timbro sends the administrator back, or None when Odoo has no address Timbro accepts."""
    parts = urlsplit(base_url or "")
    if parts.path.strip("/") or not parts.hostname:
        return None
    if parts.scheme == "https" and parts.hostname not in (*LOOPBACK_HOSTS, "localhost"):
        return f"https://{parts.netloc}{CALLBACK_PATH}"
    if parts.scheme == "http" and parts.hostname in LOOPBACK_HOSTS:
        return f"http://{parts.netloc}{CALLBACK_PATH}"
    return None


def new_signing_key():
    """A new RSA key: its PEM, which stays in Odoo, and its public JWK, named by its RFC 7638 thumbprint."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = key.public_key().public_numbers()
    public = {
        "e": _b64url(numbers.e.to_bytes((numbers.e.bit_length() + 7) // 8, "big")),
        "kty": "RSA",
        "n": _b64url(numbers.n.to_bytes((numbers.n.bit_length() + 7) // 8, "big")),
    }
    kid = _b64url(hashlib.sha256(json.dumps(public, separators=(",", ":"), sort_keys=True).encode()).digest())
    pem = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode("ascii")
    return pem, {**public, "kid": kid, "use": "sig", "alg": "RS256"}


class TimbroSignIn(models.TransientModel):
    """An administrator's sign-in to Timbro that connects a company, from the start until Odoo registers.

    In a browser that can come back to Odoo, the sign-in is an authorization request with PKCE. Otherwise
    Odoo opens Timbro with a device code and waits until the administrator approves it. Either way, the
    person's token only lets Odoo register the company's own machine client, whose private key never leaves Odoo.
    """

    _name = "timbro.sign.in"
    _description = "Timbro sign-in"

    company_id = fields.Many2one("res.company", required=True, readonly=True, ondelete="cascade")
    flow = fields.Selection([("code", "Browser"), ("device", "Device code")], required=True, readonly=True)
    issuer = fields.Char(readonly=True)
    token_endpoint = fields.Char(readonly=True)
    redirect_uri = fields.Char(readonly=True)
    oauth_state = fields.Char(groups="base.group_system")
    code_verifier = fields.Char(groups="base.group_system")
    device_code = fields.Char(groups="base.group_system")
    user_code = fields.Char(string="Code", readonly=True)
    verification_url = fields.Char(string="Timbro", readonly=True)
    interval = fields.Integer(readonly=True)
    expires_at = fields.Datetime(readonly=True)

    @api.model
    def _start(self, company):
        """Begin connecting `company`; return the action that takes the administrator to Timbro."""
        company._timbro_check_connectable()
        metadata = self._discover()
        redirect_uri = callback_uri(company.get_base_url())
        values = {
            "company_id": company.id,
            "issuer": metadata["issuer"],
            "token_endpoint": metadata["token_endpoint"],
            "expires_at": fields.Datetime.now() + SIGN_IN_LIFETIME,
        }
        if redirect_uri:
            sign_in = self.create(
                {
                    **values,
                    "flow": "code",
                    "redirect_uri": redirect_uri,
                    "oauth_state": secrets.token_urlsafe(32),
                    "code_verifier": secrets.token_urlsafe(48),
                }
            )
            return {
                "type": "ir.actions.act_url",
                "url": sign_in._authorization_url(metadata["authorization_endpoint"]),
                "target": "self",
            }
        answer = self._send(
            "POST",
            metadata["device_authorization_endpoint"],
            form={"client_id": CLIENT_ID, "scope": CONNECT_SCOPE, "resource": f"{metadata['issuer']}/v1"},
        )
        sign_in = self.create(
            {
                **values,
                "flow": "device",
                "device_code": answer["device_code"],
                "user_code": answer["user_code"],
                "verification_url": answer.get("verification_uri_complete") or answer["verification_uri"],
                "interval": answer.get("interval") or DEVICE_INTERVAL,
                "expires_at": fields.Datetime.now() + timedelta(seconds=answer["expires_in"]),
            }
        )
        return {
            "type": "ir.actions.act_window",
            "name": self.env._("Connect with Timbro"),
            "res_model": self._name,
            "res_id": sign_in.id,
            "views": [(False, "form")],
            "target": "new",
        }

    def _authorization_url(self, endpoint):
        self.ensure_one()
        challenge = _b64url(hashlib.sha256(self.code_verifier.encode("ascii")).digest())
        query = {
            "response_type": "code",
            "client_id": CLIENT_ID,
            "redirect_uri": self.redirect_uri,
            "scope": CONNECT_SCOPE,
            "state": self.oauth_state,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "resource": f"{self.issuer}/v1",
        }
        return f"{endpoint}?{urlencode(query)}"

    @api.model
    def _from_state(self, state):
        """The current user's pending browser sign-in that `state` names; empty when it expired or is unknown."""
        if not state:
            return self.browse()
        return self.search(
            [
                ("flow", "=", "code"),
                ("oauth_state", "=", state),
                ("create_uid", "=", self.env.uid),
                ("expires_at", ">", fields.Datetime.now()),
            ],
            limit=1,
        )

    def _complete_authorization(self, *, code, issuer, error):
        """Finish a browser sign-in with what Timbro sent back to the callback."""
        if not self:
            raise UserError(self.env._("This sign-in expired. Connect again from Settings."))
        self.ensure_one()
        if error == "access_denied":
            raise UserError(self.env._("You did not approve the connection in Timbro."))
        if error or not code:
            raise UserError(self.env._("Timbro did not complete the sign-in (%(code)s).", code=error or "no_code"))
        if issuer != self.issuer:
            raise UserError(self.env._("The answer did not come from Timbro. Connect again from Settings."))
        token = self._token(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
                "client_id": CLIENT_ID,
                "code_verifier": self.code_verifier,
                "resource": f"{self.issuer}/v1",
            }
        )
        self._register_client(self.company_id, self.issuer, token)
        self.sudo().unlink()

    def poll_approval(self):
        """Ask Timbro once whether the administrator approved the device code, and connect when they did.

        The dialog calls this until it gets an outcome: ``pending`` with the seconds to wait before asking
        again, ``declined`` or ``expired`` with what to tell the administrator, or ``connected`` with the
        action that shows the result.
        """
        self.ensure_one()
        if self.expires_at <= fields.Datetime.now():
            return self._device_expired()
        status, answer = self._request(
            "POST",
            self.token_endpoint,
            form={"grant_type": DEVICE_GRANT, "device_code": self.device_code, "client_id": CLIENT_ID},
        )
        error = answer.get("error") if status != 200 else None
        if error == "slow_down":
            self.interval += DEVICE_INTERVAL
        if error in ("authorization_pending", "slow_down"):
            return {"status": "pending", "interval": self.interval}
        if error == "access_denied":
            return {
                "status": "declined",
                "message": self.env._("The connection was declined in Timbro. Close this window to start over."),
            }
        if error == "expired_token":
            return self._device_expired()
        if status != 200 or not answer.get("access_token"):
            raise self._unexpected(status, answer)
        company = self.company_id
        self._register_client(company, self.issuer, answer["access_token"])
        self.sudo().unlink()
        return {
            "status": "connected",
            "action": {
                "type": "ir.actions.client",
                "tag": "display_notification",
                "params": {
                    "title": self.env._("Connected to Timbro"),
                    "message": company.timbro_setup_heading,
                    "type": "success",
                    "next": {"type": "ir.actions.client", "tag": "soft_reload"},
                },
            },
        }

    def _device_expired(self):
        return {"status": "expired", "message": self.env._("The code expired. Close this window and connect again.")}

    @api.model
    def _connect_approved_company(self, company, connect_token):
        """Connect `company` with a connect token issued after its administrator approved in Portal Timbro.

        A database that Timbro creates for a business arrives connected this way: the person already chose the
        business and approved in Portal, so Odoo only registers its own key, as at the end of a sign-in.
        """
        company._timbro_check_connectable()
        self._register_client(company, self._discover()["issuer"], connect_token)
        return company._timbro_integration()

    @api.model
    def _register_client(self, company, issuer, connect_token):
        """Register the company's machine client with the person's connect token, then connect with it."""
        issued = self._send("POST", f"{issuer}/v1/integrations/registration-tokens", bearer=connect_token, expected=201)
        if _origin(issued["registrationEndpoint"]) != issuer:
            raise self._unexpected(201, {"error": "registration_endpoint_mismatch"})
        private_key, public_key = new_signing_key()
        registered = self._send(
            "POST",
            issued["registrationEndpoint"],
            bearer=issued["token"],
            body={
                "client_name": f"Odoo · {company.name}",
                "token_endpoint_auth_method": "private_key_jwt",
                "grant_types": ["client_credentials"],
                "jwks": {"keys": [public_key]},
                "resources": [issued["resource"]],
                "software_id": "odoo-timbro",
                "software_version": client.VERSION,
            },
            expected=201,
        )
        company._timbro_connect(registered["client_id"], private_key, public_key["kid"])

    def _token(self, form):
        status, answer = self._request("POST", self.token_endpoint, form=form)
        if status != 200 or not answer.get("access_token"):
            raise self._unexpected(status, answer)
        return answer["access_token"]

    @api.model
    def _discover(self):
        """Timbro's authorization server metadata, refusing endpoints off the API origin."""
        origin = client.api_origin()
        metadata = self._send("GET", f"{origin}/.well-known/oauth-authorization-server")
        endpoints = ("token_endpoint", "device_authorization_endpoint", "registration_endpoint")
        if metadata.get("issuer") != origin or any(_origin(metadata.get(name)) != origin for name in endpoints):
            raise self._unexpected(200, {"error": "authorization_server_mismatch"})
        return metadata

    @api.model
    def _send(self, method, url, *, form=None, body=None, bearer=None, expected=200):
        status, answer = self._request(method, url, form=form, body=body, bearer=bearer)
        if status != expected:
            raise self._unexpected(status, answer)
        return answer

    @api.model
    def _request(self, method, url, *, form=None, body=None, bearer=None):
        headers = {"Accept": "application/json", "User-Agent": client.APPLICATION}
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        try:
            response = client.shared_http_client().request(
                method, url, data=form, json=body, headers=headers, follow_redirects=False
            )
        except httpx.HTTPError as error:
            _logger.warning("Timbro sign-in could not reach %s: %s", url, error)
            raise UserError(
                self.env._("We could not reach Timbro. Check Odoo's Internet connection and try again.")
            ) from error
        try:
            answer = response.json()
        except ValueError:
            answer = {}
        return response.status_code, answer if isinstance(answer, dict) else {}

    @api.model
    def _unexpected(self, status, answer):
        code = answer.get("error") or answer.get("code") or f"http_{status}"
        _logger.warning("Timbro sign-in refused: HTTP %s %s", status, code)
        return UserError(
            self.env._(
                "Timbro could not connect this company (%(code)s). Connect again; if it keeps happening, contact us.",
                code=code,
            )
        )
