# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Grammar of the Timbro "Clave de facturación" (a sandbox Source connection bearer)."""

from __future__ import annotations

import base64
import re


BILLING_KEY_PATTERN = re.compile(r"^tmb_sandbox_([A-Za-z0-9_-]{22})\.([A-Za-z0-9_-]{43})$")


def _canonical_segment(segment: str, byte_length: int) -> bool:
    try:
        decoded = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
    except (TypeError, ValueError):
        return False
    encoded = base64.urlsafe_b64encode(decoded).rstrip(b"=").decode("ascii")
    return len(decoded) == byte_length and encoded == segment


def is_billing_key(key) -> bool:
    match = BILLING_KEY_PATTERN.fullmatch(key) if isinstance(key, str) else None
    if not match:
        return False
    key_id, secret_segment = match.groups()
    return _canonical_segment(key_id, 16) and _canonical_segment(secret_segment, 32)
