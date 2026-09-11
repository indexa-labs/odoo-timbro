"""Terminalize attempts created with the removed exchange protocol."""


LEGACY_ACTIVE_STATES = (
    "queued_create",
    "pending_approval",
    "approved",
    "credential_received",
    "cancel_requested",
)


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        SELECT secret_namespace
         FROM l10n_do_timbro_connection_attempt
         WHERE state IN %s
            OR state = 'action_required'
        """,
        (LEGACY_ACTIVE_STATES,),
    )
    namespaces = [row[0] for row in cr.fetchall() if row[0]]
    for namespace in namespaces:
        cr.execute(
            "DELETE FROM ir_config_parameter WHERE key LIKE %s",
            (f"l10n_do_timbro.connection.{namespace}.%",),
        )
    cr.execute(
        """
        UPDATE l10n_do_timbro_connection_attempt
           SET state = 'action_required',
               active_company_key = NULL,
               resume_state = NULL,
               next_attempt_at = NULL,
               lease_token = NULL,
               lease_until = NULL,
               completed_at = COALESCE(completed_at, NOW()),
               last_error_code = 'connection_protocol_migrated',
               last_error_message = 'This connection request used an obsolete exchange protocol; start a new connection.'
         WHERE state IN %s
            OR state = 'action_required'
        """,
        (LEGACY_ACTIVE_STATES,),
    )
    cr.execute(
        "ALTER TABLE l10n_do_timbro_connection_attempt DROP COLUMN IF EXISTS code_challenge"
    )
