# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

# Register the abstract model before its native accounting/POS consumers.
from . import document_mixin
from . import (
    account_move,
    account_move_snapshot,
    account_move_send,
    account_tax,
    attachment,
    client,
    company,
    integration_checklist,
    l10n_latam_document_type,
    module_lifecycle,
    onboarding_onboarding,
    onboarding_onboarding_step,
    outbox,
    projection,
    res_config_settings,
    res_partner,
    timbro_integration,
    uom_uom,
)
