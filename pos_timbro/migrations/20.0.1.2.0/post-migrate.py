# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Drop the per-register credential pointer; Checkout stays blocked until an administrator pastes the key."""
    if not version:
        return
    cr.execute(
        "ALTER TABLE pos_config "
        "DROP COLUMN IF EXISTS checkout_api_credential_env, "
        "DROP COLUMN IF EXISTS checkout_api_origin, "
        "DROP COLUMN IF EXISTS checkout_environment"
    )
    cr.execute(
        "ALTER TABLE pos_timbro_checkout_attempt "
        "DROP COLUMN IF EXISTS idempotency_key, "
        "DROP COLUMN IF EXISTS cancel_idempotency_key"
    )
    cr.execute("SELECT count(*) FROM pos_config WHERE checkout_enabled")
    if cr.fetchone()[0]:
        _logger.warning("Timbro Checkout is blocked until an administrator pastes the payments key in Settings.")
