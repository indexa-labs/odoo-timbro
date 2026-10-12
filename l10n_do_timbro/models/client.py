# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

# `_lt` only marks text for extraction; the Odoo layer translates it with `env._` (see `mapping_error_text`).
# pylint: disable=prefer-env-translation

"""What Odoo adds to the Timbro client for electronic invoicing."""

import ast
from pathlib import Path

from odoo.addons.timbro.models.client import TimbroRefusal, localized_text
from odoo.tools.translate import get_translated_module

from ..mapping.errors import _lt

_MANIFEST = ast.literal_eval((Path(__file__).parents[1] / "__manifest__.py").read_text())
APPLICATION = f"odoo-l10n_do_timbro/{_MANIFEST['version']}"
MODULE = get_translated_module(__name__)


def mapping_error_text(error, env) -> tuple[str, str]:
    """Return the translated message and next action of a `MappingError`."""
    return (
        localized_text(env, MODULE, error.message, error.params),
        localized_text(env, MODULE, error.action, error.params),
    )


def find_invoice(client, invoice_reference: str) -> dict | None:
    """Return the invoice Timbro holds for a reference, or None when it holds none."""
    invoices = client.invoices.list(invoice_reference=invoice_reference)["data"]
    if len(invoices) > 1:
        raise TimbroRefusal(
            "invoice_reference_response_invalid",
            _lt("Timbro sent an invoice lookup that Odoo does not recognize"),
            retryable=True,
            action=_lt("Try again; if it keeps happening, contact us."),
        )
    if invoices and invoices[0].get("invoiceReference") != invoice_reference:
        raise TimbroRefusal(
            "invoice_reference_response_invalid",
            _lt("The received invoice does not match the requested reference"),
            action=_lt("Check it in Timbro before trying again."),
        )
    return invoices[0] if invoices else None
