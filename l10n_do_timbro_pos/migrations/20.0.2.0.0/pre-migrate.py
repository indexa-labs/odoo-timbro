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
    """Transfer Step-1 POS statutory fields to l10n_do_pos and normalize numeric e-CF payment forms."""
    if not version:
        return

    transferred_fields = (
        "field_pos_payment_method__l10n_do_payment_form",
        "field_pos_order__l10n_do_government_entity_kind",
        "field_pos_order__l10n_do_government_authority_reference",
        "field_pos_order__l10n_do_special_regime_basis_kind",
        "field_pos_order__l10n_do_special_regime_authority_reference",
    )
    cr.execute(
        """
        DELETE FROM ir_model_data
         WHERE module = 'l10n_do_timbro_pos'
           AND name = ANY(%s)
           AND EXISTS (
               SELECT 1
                 FROM ir_model_data dst
                WHERE dst.module = 'l10n_do_pos'
                  AND dst.name = ir_model_data.name
           )
        """,
        (list(transferred_fields),),
    )
    cr.execute(
        """
        UPDATE ir_model_data
           SET module = 'l10n_do_pos'
         WHERE module = 'l10n_do_timbro_pos'
           AND name = ANY(%s)
        """,
        (list(transferred_fields),),
    )

    if _column_exists(cr, "pos_payment_method", "l10n_do_payment_form"):
        cr.execute(
            """
            UPDATE pos_payment_method
               SET l10n_do_payment_form = CASE l10n_do_payment_form
                   WHEN '1' THEN 'cash'
                   WHEN '2' THEN 'bank'
                   WHEN '3' THEN 'card'
                   WHEN '4' THEN NULL
                   WHEN '5' THEN 'gift'
                   WHEN '6' THEN 'barter'
                   WHEN '8' THEN 'other'
                   ELSE l10n_do_payment_form
               END
             WHERE l10n_do_payment_form IN ('1', '2', '3', '4', '5', '6', '8')
            """
        )
