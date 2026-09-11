"""Validation and proof derivation for the environment-backed Source bearer."""

from __future__ import annotations

import base64
import hashlib
import hmac
import re


SOURCE_CREDENTIAL_PATTERN = re.compile(
    r"^tmb_(sandbox|certification|production)_([A-Za-z0-9_-]{22})\.([A-Za-z0-9_-]{43})$"
)


class SourceCredentialError(ValueError):
    """The deployment bearer does not match the reviewed Source grammar."""


def _digest_segment(secret_segment: str) -> str:
    digest = hashlib.sha256(secret_segment.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _canonical_segment(segment: str, byte_length: int) -> bool:
    try:
        decoded = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except (TypeError, ValueError):
        return False
    encoded = base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii")
    return len(decoded) == byte_length and encoded == segment


def credential_proof(credential: str, environment: str) -> tuple[str, str]:
    if not isinstance(credential, str):
        raise SourceCredentialError("The deployment credential has an invalid format")
    match = SOURCE_CREDENTIAL_PATTERN.fullmatch(credential or "")
    if not match:
        raise SourceCredentialError("The deployment credential has an invalid format")
    credential_environment, key_id, secret_segment = match.groups()
    if not _canonical_segment(key_id, 16) or not _canonical_segment(secret_segment, 32):
        raise SourceCredentialError("The deployment credential has an invalid format")
    if credential_environment != environment:
        raise SourceCredentialError("The deployment credential environment does not match Odoo")
    return key_id, _digest_segment(secret_segment)


def credential_matches(
    credential: str,
    environment: str,
    expected_key_id: str,
    expected_secret_sha256: str,
) -> bool:
    try:
        key_id, secret_sha256 = credential_proof(credential, environment)
    except SourceCredentialError:
        return False
    return hmac.compare_digest(key_id, expected_key_id or "") and hmac.compare_digest(
        secret_sha256, expected_secret_sha256 or ""
    )
