-- Neutralize a copied Odoo Community 19 database before exposing it.

-- Clear fiscal authority and readiness while retaining fiscal records.
UPDATE res_company
   SET timbro_origin = NULL,
       timbro_source_connection_id = NULL,
       timbro_credential_parameter = NULL,
       timbro_connection_state = 'not_configured',
       timbro_fiscal_readiness_state = 'unknown',
       timbro_custody_readiness_state = 'unknown',
       timbro_legal_issuer_id = NULL,
       timbro_payment_readiness_state = 'not_configured',
       timbro_received_sync_cursor = NULL,
       timbro_received_sync_source_connection_id = NULL,
       timbro_received_sync_environment = NULL,
       timbro_received_sync_state = 'not_started',
       timbro_received_last_sync_at = NULL,
       timbro_received_sync_error = NULL,
       timbro_readiness_message = NULL,
       timbro_last_checked_at = NULL;

DELETE FROM l10n_do_timbro_numbering_readiness;

-- Retain outbound work for audit, but prevent it from running in this copy.
UPDATE l10n_do_timbro_outbox
   SET state = 'blocked',
       next_attempt_at = NULL,
       lease_until = NULL,
       lease_token = NULL,
       last_error_code = 'database_neutralized',
       last_error_message = 'Outbound Timbro work was blocked while neutralizing a copied database.',
       completed_at = NULL
 WHERE state IN ('pending', 'retry', 'processing');

-- Retain inbound evidence, but prevent incomplete work from resuming here.
UPDATE l10n_do_timbro_received_document
   SET hydration_state = 'action_required',
       next_attempt_at = NULL,
       lease_until = NULL,
       lease_token = NULL,
       last_error_code = 'database_neutralized',
       last_error_message = 'Inbound Timbro work was blocked while neutralizing a copied database.'
 WHERE hydration_state IN ('metadata_pending', 'artifact_pending', 'retry', 'processing');

UPDATE l10n_do_timbro_received_response_outbox
   SET state = 'blocked',
       next_attempt_at = NULL,
       lease_until = NULL,
       lease_token = NULL,
       last_error_code = 'database_neutralized',
       last_error_message = 'The commercial response belongs to the source database and cannot be resumed.'
 WHERE state IN ('pending', 'retry', 'processing');

-- Retain the connection audit trail without resuming work from the source.
UPDATE l10n_do_timbro_connection_attempt
   SET state = 'action_required',
       active_company_key = NULL,
       resume_state = NULL,
       next_attempt_at = NULL,
       lease_until = NULL,
       lease_token = NULL,
       last_error_code = 'database_neutralized',
       last_error_message = 'This connection attempt belongs to the source database and cannot be resumed.'
 WHERE state IN ('queued_create', 'pending_approval', 'approved', 'cancel_requested')
    OR (state = 'action_required' AND resume_state IN (
        'queued_create', 'pending_approval', 'approved', 'cancel_requested'
    ));

-- Reset the installation identity and current authorization secrets so the
-- copied database receives a new identity before any new connection.
DELETE FROM ir_config_parameter
 WHERE key = 'l10n_do_timbro.installation_id'
    OR key LIKE 'l10n_do_timbro.connection.%';
