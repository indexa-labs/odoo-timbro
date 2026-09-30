# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Preserve the legacy Timbro POS route when introducing shared POS families."""


def _has_table(cr, table):
    cr.execute("SELECT to_regclass(%s)", [f"public.{table}"])
    return cr.fetchone()[0] is not None


def _has_column(cr, table, column):
    if not _has_table(cr, table):
        return False
    cr.execute(
        """
        SELECT 1
          FROM information_schema.columns
         WHERE table_schema = current_schema()
           AND table_name = %s
           AND column_name = %s
        """,
        [table, column],
    )
    return cr.fetchone() is not None


def _valid_checkout_types_expression(allowed_types):
    return f"""CASE
        WHEN jsonb_typeof({allowed_types}) = 'array' THEN
            CASE
                WHEN jsonb_array_length({allowed_types}) > 0 THEN NOT EXISTS (
                    SELECT 1
                      FROM jsonb_array_elements_text({allowed_types}) AS allowed_type(value)
                     WHERE allowed_type.value IS NULL
                        OR allowed_type.value NOT IN ('consumer', 'fiscal_credit', 'government')
                )
                ELSE FALSE
            END
        ELSE FALSE
    END"""


def _evidence_terms(cr):
    terms = [
        f"pos_order.{column} IS NOT NULL"
        for column in (
            "timbro_document_code",
            "timbro_source_id",
            "timbro_operation_id",
            "timbro_fiscal_number",
            "timbro_accepted_at",
            "timbro_signed_document_artifact_id",
            "timbro_printed_representation_artifact_id",
        )
        if _has_column(cr, "pos_order", column)
    ]
    if _has_column(cr, "pos_order", "timbro_operation_status"):
        terms.append("pos_order.timbro_operation_status NOT IN ('not_queued', '')")
    if _has_column(cr, "pos_order", "l10n_do_pos_fiscal_family"):
        terms.append("pos_order.l10n_do_pos_fiscal_family = 'e'")

    for table, foreign_key in (
        ("l10n_do_timbro_outbox", "pos_order_id"),
        ("pos_timbro_fiscal_reference_outbox", "pos_order_id"),
    ):
        if _has_column(cr, table, foreign_key):
            terms.append(
                f"EXISTS (SELECT 1 FROM {table} fiscal_outbox WHERE fiscal_outbox.{foreign_key} = pos_order.id)"
            )

    if _has_column(cr, "pos_order", "account_move"):
        move_identity_terms = [
            f"fiscal_move.{column} IS NOT NULL"
            for column in (
                "timbro_source_id",
                "timbro_operation_id",
                "timbro_fiscal_number",
                "timbro_accepted_at",
                "timbro_signed_document_artifact_id",
                "timbro_printed_representation_artifact_id",
            )
            if _has_column(cr, "account_move", column)
        ]
        if move_identity_terms:
            terms.append(
                "EXISTS (SELECT 1 FROM account_move fiscal_move "
                "WHERE fiscal_move.id = pos_order.account_move "
                "AND (" + " OR ".join(move_identity_terms) + "))"
            )

    if _has_column(cr, "account_move", "timbro_pos_fiscal_origin_id"):
        move_identity_terms = [
            f"fiscal_move.{column} IS NOT NULL"
            for column in (
                "timbro_source_id",
                "timbro_operation_id",
                "timbro_fiscal_number",
                "timbro_accepted_at",
                "timbro_signed_document_artifact_id",
                "timbro_printed_representation_artifact_id",
            )
            if _has_column(cr, "account_move", column)
        ]
        if move_identity_terms:
            terms.append(
                "EXISTS (SELECT 1 FROM account_move fiscal_move "
                "WHERE fiscal_move.timbro_pos_fiscal_origin_id = pos_order.id "
                "AND (" + " OR ".join(move_identity_terms) + "))"
            )

    if _has_column(cr, "pos_timbro_checkout_attempt", "order_id"):
        if _has_column(cr, "pos_timbro_checkout_attempt", "request_json"):
            allowed_types = _valid_checkout_types_expression("fiscal_attempt.request_json->'invoicing'->'allowedTypes'")
            terms.append(
                "EXISTS (SELECT 1 FROM pos_timbro_checkout_attempt fiscal_attempt "
                "WHERE fiscal_attempt.order_id = pos_order.id "
                f"AND ({allowed_types}))"
            )

    return terms


def _evidence_cte(cr):
    terms = _evidence_terms(cr)
    if not terms:
        return "WITH RECURSIVE e_series_orders(id) AS (SELECT id FROM pos_order WHERE FALSE)"
    return (
        "WITH RECURSIVE e_series_orders(id) AS ("
        + " UNION ".join(
            ["SELECT pos_order.id FROM pos_order WHERE " + " OR ".join(terms)]
            + (
                [
                    "SELECT refund_line.order_id FROM pos_order_line refund_line "
                    "JOIN pos_order_line original_line "
                    "ON original_line.id = refund_line.refunded_orderline_id "
                    "JOIN e_series_orders original_order ON original_order.id = original_line.order_id"
                ]
                if _has_column(cr, "pos_order_line", "refunded_orderline_id")
                and _has_column(cr, "pos_order_line", "order_id")
                else []
            )
        )
        + ")"
    )


def _raise_if_any(cr, query, message):
    cr.execute(query)
    if cr.fetchone():
        raise RuntimeError(message)


def _assert_no_ambiguous_checkout_attempts(cr, evidence_cte):
    if not _has_column(cr, "pos_timbro_checkout_attempt", "order_id"):
        return
    allowed_types = (
        _valid_checkout_types_expression("attempt.request_json->'invoicing'->'allowedTypes'")
        if _has_column(cr, "pos_timbro_checkout_attempt", "request_json")
        else "FALSE"
    )
    # Fragments here use only fixed identifiers from _evidence_terms and the valid-type allowlist.
    # pylint: disable-next=sql-injection
    cr.execute(
        f"""{evidence_cte}
            SELECT attempt.id
              FROM pos_timbro_checkout_attempt attempt
              JOIN pos_order ON pos_order.id = attempt.order_id
             WHERE NOT ({allowed_types})
               AND NOT EXISTS (
                    SELECT 1 FROM e_series_orders
                     WHERE e_series_orders.id = pos_order.id
               )
             LIMIT 1"""
    )
    if cr.fetchone():
        raise RuntimeError(
            "Cannot upgrade POS fiscal routing: a Checkout attempt has no retained E-series evidence. "
            "Review that attempt and its fiscal outcome before upgrading."
        )


def migrate(cr, version):
    if not version or not _has_column(cr, "pos_config", "timbro_enabled"):
        return
    required_columns = (
        ("pos_config", "l10n_do_pos_fiscal_family"),
        ("pos_session", "l10n_do_pos_fiscal_family"),
        ("pos_order", "l10n_do_pos_fiscal_family"),
    )
    if any(not _has_column(cr, table, column) for table, column in required_columns):
        raise RuntimeError(
            "Cannot upgrade POS fiscal routing: the shared fiscal-family fields are missing. "
            "Install the Dominican POS base module before upgrading Timbro POS."
        )

    evidence_cte = _evidence_cte(cr)
    _assert_no_ambiguous_checkout_attempts(cr, evidence_cte)

    _raise_if_any(
        cr,
        """SELECT id FROM pos_config
             WHERE timbro_enabled IS TRUE
               AND l10n_do_pos_fiscal_family = 'b'
             LIMIT 1""",
        "Cannot upgrade POS fiscal routing: a register has conflicting B and legacy Timbro routes.",
    )
    _raise_if_any(
        cr,
        f"""{evidence_cte}
            SELECT pos_order.id
              FROM pos_order
             WHERE pos_order.l10n_do_pos_fiscal_family = 'b'
               AND EXISTS (
                    SELECT 1 FROM e_series_orders
                     WHERE e_series_orders.id = pos_order.id
               )
             LIMIT 1""",
        "Cannot upgrade POS fiscal routing: an order has conflicting B and retained E-series evidence.",
    )
    _raise_if_any(
        cr,
        f"""{evidence_cte}
            SELECT pos_session.id
              FROM pos_session
             WHERE pos_session.l10n_do_pos_fiscal_family = 'b'
               AND EXISTS (
                    SELECT 1 FROM pos_order
                    JOIN e_series_orders ON e_series_orders.id = pos_order.id
                    WHERE pos_order.session_id = pos_session.id
               )
             LIMIT 1""",
        "Cannot upgrade POS fiscal routing: a session has conflicting B and retained E-series evidence.",
    )
    _raise_if_any(
        cr,
        f"""{evidence_cte}
            SELECT pos_order.id
              FROM pos_order
              JOIN pos_session ON pos_session.id = pos_order.session_id
             WHERE pos_order.l10n_do_pos_fiscal_family = 'b'
               AND pos_session.l10n_do_pos_fiscal_family = 'e'
             LIMIT 1""",
        "Cannot upgrade POS fiscal routing: a session contains conflicting B and E-series orders.",
    )

    if _has_column(cr, "pos_session", "state"):
        _raise_if_any(
            cr,
            f"""{evidence_cte}
                SELECT pos_session.id
                  FROM pos_session
                  JOIN pos_config ON pos_config.id = pos_session.config_id
                 WHERE pos_session.state <> 'closed'
                   AND pos_session.l10n_do_pos_fiscal_family IS NULL
                   AND pos_config.timbro_enabled IS TRUE
                   AND NOT EXISTS (
                        SELECT 1 FROM pos_order
                        JOIN e_series_orders ON e_series_orders.id = pos_order.id
                        WHERE pos_order.session_id = pos_session.id
                   )
                 LIMIT 1""",
            (
                "Cannot upgrade POS fiscal routing: finish, reconcile, and close active POS sessions "
                "whose route cannot be established."
            ),
        )

    cr.execute(
        """UPDATE pos_config
              SET l10n_do_pos_fiscal_family = 'e'
            WHERE timbro_enabled IS TRUE
              AND l10n_do_pos_fiscal_family IS NULL"""
    )
    # CTE identifiers and predicates are built only from _evidence_terms' schema-checked allowlist.
    # pylint: disable-next=sql-injection
    cr.execute(
        f"""{evidence_cte}
            UPDATE pos_session
               SET l10n_do_pos_fiscal_family = 'e'
             WHERE l10n_do_pos_fiscal_family IS NULL
               AND EXISTS (
                    SELECT 1 FROM pos_order
                    JOIN e_series_orders ON e_series_orders.id = pos_order.id
                    WHERE pos_order.session_id = pos_session.id
               )"""
    )
    # CTE identifiers and predicates are built only from _evidence_terms' schema-checked allowlist.
    # pylint: disable-next=sql-injection
    cr.execute(
        f"""{evidence_cte}
            UPDATE pos_order
               SET l10n_do_pos_fiscal_family = 'e'
             WHERE l10n_do_pos_fiscal_family IS NULL
               AND EXISTS (
                    SELECT 1 FROM e_series_orders
                     WHERE e_series_orders.id = pos_order.id
               )"""
    )
