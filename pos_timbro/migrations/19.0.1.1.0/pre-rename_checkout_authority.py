# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Move the pre-release Checkout authority fields to their explicit API names."""


def _columns(cr):
    cr.execute(
        """SELECT column_name
             FROM information_schema.columns
            WHERE table_schema = current_schema()
              AND table_name = 'pos_config'
              AND column_name IN (
                  'checkout_origin', 'checkout_api_origin',
                  'checkout_credential_env', 'checkout_api_credential_env'
              )"""
    )
    return {row[0] for row in cr.fetchall()}


def _rename_or_merge(cr, columns, old, new):
    if old not in columns:
        return
    if new in columns:
        cr.execute(
            f'UPDATE pos_config SET "{new}" = COALESCE("{new}", "{old}")'  # noqa: S608
        )
        cr.execute(f'ALTER TABLE pos_config DROP COLUMN "{old}"')  # noqa: S608
        return
    cr.execute(f'ALTER TABLE pos_config RENAME COLUMN "{old}" TO "{new}"')  # noqa: S608


def migrate(cr, version):
    columns = _columns(cr)
    _rename_or_merge(cr, columns, "checkout_origin", "checkout_api_origin")
    _rename_or_merge(
        cr,
        columns,
        "checkout_credential_env",
        "checkout_api_credential_env",
    )
