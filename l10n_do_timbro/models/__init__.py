# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

# Register the abstract model before its native accounting/POS consumers.
from . import fiscal_projection
from . import (
    account_move,
    account_move_send,
    account_tax,
    attachment,
    billing_key,
    client,
    company,
    install_presets,
    l10n_latam_document_type,
    module_lifecycle,
    numbering_readiness,
    outbox,
    projection,
    received_document,
    received_line,
    received_response,
    res_config_settings,
    uom_uom,
    webhook,
)
