# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later


def _column_exists(cr, table, column):
    cr.execute(
        """
        SELECT 1
          FROM information_schema.columns
         WHERE table_schema = 'public' AND table_name = %s AND column_name = %s
        """,
        (table, column),
    )
    return bool(cr.fetchone())


def migrate(cr, version):
    """Backfill account.move.timbro_mode from each move's latest outbox row."""
    if not version:
        return
    if not (_column_exists(cr, "account_move", "timbro_mode") and _column_exists(cr, "l10n_do_timbro_outbox", "mode")):
        return
    cr.execute(
        """
        UPDATE account_move AS m
           SET timbro_mode = o.mode
          FROM (
                SELECT DISTINCT ON (move_id) move_id, company_id, mode
                  FROM l10n_do_timbro_outbox
                 WHERE mode IS NOT NULL
                 ORDER BY move_id, id DESC
               ) AS o
         WHERE m.id = o.move_id
           AND m.company_id = o.company_id
           AND m.timbro_mode IS NULL
        """
    )
