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
    """Transfer Step-1 statutory field ownership to l10n_do_fiscal and preserve existing data."""
    if not version:
        return

    transferred_fields = (
        "field_res_partner__l10n_do_government_entity_kind",
        "field_account_move__l10n_do_government_entity_kind",
        "field_account_move__l10n_do_government_authority_reference",
        "field_account_move__l10n_do_special_regime_basis_kind",
        "field_account_move__l10n_do_special_regime_authority_reference",
    )
    cr.execute(
        """
        DELETE FROM ir_model_data
         WHERE module = 'l10n_do_timbro'
           AND name = ANY(%s)
           AND EXISTS (
               SELECT 1
                 FROM ir_model_data dst
                WHERE dst.module = 'l10n_do_fiscal'
                  AND dst.name = ir_model_data.name
           )
        """,
        (list(transferred_fields),),
    )
    cr.execute(
        """
        UPDATE ir_model_data
           SET module = 'l10n_do_fiscal'
         WHERE module = 'l10n_do_timbro'
           AND name = ANY(%s)
        """,
        (list(transferred_fields),),
    )

    if _column_exists(cr, "account_move_line", "l10n_do_timbro_item_kind") and _column_exists(
        cr, "account_move_line", "l10n_do_item_kind"
    ):
        cr.execute(
            """
            UPDATE account_move_line
               SET l10n_do_item_kind = CASE l10n_do_timbro_item_kind
                   WHEN 'good' THEN 'goods'
                   WHEN 'service' THEN 'service'
               END
             WHERE l10n_do_timbro_item_kind IN ('good', 'service')
            """
        )

    if _column_exists(cr, "product_template", "l10n_do_timbro_item_kind") and _column_exists(
        cr, "product_template", "l10n_do_item_kind"
    ):
        cr.execute(
            """
            UPDATE product_template
               SET l10n_do_item_kind = CASE l10n_do_timbro_item_kind
                   WHEN 'good' THEN 'goods'
                   WHEN 'service' THEN 'service'
               END
             WHERE l10n_do_timbro_item_kind IN ('good', 'service')
            """
        )

    if _column_exists(cr, "account_tax", "l10n_do_special_regime_additional_code") and _column_exists(
        cr, "account_tax", "l10n_do_additional_tax_code"
    ):
        cr.execute(
            """
            UPDATE account_tax
               SET l10n_do_additional_tax_code = l10n_do_special_regime_additional_code
             WHERE l10n_do_additional_tax_code IS NULL
               AND l10n_do_special_regime_additional_code IS NOT NULL
            """
        )
