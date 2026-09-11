# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Preserve pre-release tip configuration and require complete refund evidence."""


def _columns(cr, table, names):
    cr.execute(
        """SELECT column_name
             FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = %s
              AND column_name = ANY(%s)""",
        [table, list(names)],
    )
    return {row[0] for row in cr.fetchall()}


def _rename_or_merge(cr, table, columns, old, new, *, old_preferred=False):
    if old not in columns:
        return
    if new in columns:
        first, second = (old, new) if old_preferred else (new, old)
        cr.execute(
            f'UPDATE "{table}" SET "{new}" = COALESCE("{first}", "{second}")'  # noqa: S608
        )
        cr.execute(f'ALTER TABLE "{table}" DROP COLUMN "{old}"')  # noqa: S608
        return
    cr.execute(
        f'ALTER TABLE "{table}" RENAME COLUMN "{old}" TO "{new}"'  # noqa: S608
    )


def migrate(cr, version):
    config_columns = _columns(
        cr,
        "pos_config",
        {"checkout_tip_product_id", "tip_product_id"},
    )
    _rename_or_merge(
        cr,
        "pos_config",
        config_columns,
        "checkout_tip_product_id",
        "tip_product_id",
        old_preferred=True,
    )

    refund_columns = _columns(
        cr,
        "pos_timbro_checkout_refund",
        {
            "fiscal_document_id",
            "timbro_fiscal_document_id",
            "fiscal_reference",
            "fiscal_e_ncf",
            "fiscal_status",
            "state",
            "completed_at",
            "last_error_code",
            "last_error_message",
            "action",
        },
    )
    if not refund_columns:
        return
    _rename_or_merge(
        cr,
        "pos_timbro_checkout_refund",
        refund_columns,
        "fiscal_document_id",
        "timbro_fiscal_document_id",
    )
    _rename_or_merge(
        cr,
        "pos_timbro_checkout_refund",
        refund_columns,
        "fiscal_reference",
        "fiscal_e_ncf",
    )

    # The old projection did not retain Timbro's authoritative acceptance time.
    # Preserve its identifiers, but require a fresh Gateway reconciliation before
    # Odoo presents the fiscal coordination as accepted again.
    cr.execute(
        """UPDATE pos_timbro_checkout_refund
              SET fiscal_status = 'operator_required',
                  state = 'failed',
                  completed_at = NULL,
                  last_error_code = 'fiscal_acceptance_evidence_incomplete',
                  last_error_message = %s,
                  action = %s
            WHERE fiscal_status = 'accepted'""",
        [
            "The stored refund predates authoritative Timbro acceptance timestamps.",
            "Retrieve the Refund from the Gateway to reconcile its fiscal identity, e-NCF, and acceptance time.",
        ],
    )
