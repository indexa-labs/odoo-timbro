# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from datetime import timedelta


def idempotency_key(company_id: int, move_id: int, revision: int) -> str:
    """Scope HTTP replay identity even if a credential is misused by two companies."""
    return f"odoo-company-{company_id}-account-move-{move_id}-r{revision}"


def retry_delay(attempt_count: int) -> timedelta:
    """Bounded exponential delay for transport failures."""
    return timedelta(minutes=min(60, 2 ** min(max(attempt_count, 0), 6)))


def is_retryable_http(status: int | None) -> bool:
    return status is None or status == 408 or status == 425 or status == 429 or status >= 500
