-- Timbro copied-database neutralization for Odoo Community 19.
-- Run this against a disposable restore before exposing the copy. It keeps
-- invoices, fiscal identities, audit rows, and ir.attachment bytes intact.

-- Remove the current environment-backed authority and endpoint. The origin is
-- cleared as well so a copied database cannot accidentally call live Timbro.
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

-- Numbering readiness is a remote cache, not retained fiscal evidence.
DELETE FROM l10n_do_timbro_numbering_readiness;

-- Outbound work is retained for audit but can never be sent by this copy.
UPDATE l10n_do_timbro_outbox
   SET state = 'blocked',
       next_attempt_at = NULL,
       lease_until = NULL,
       lease_token = NULL,
       last_error_code = 'database_neutralized',
       last_error_message = 'Outbound Timbro work was blocked while neutralizing a copied database.',
       completed_at = NULL
 WHERE state IN ('pending', 'retry', 'processing');

-- Inbound fiscal evidence remains visible, but incomplete downloads and
-- commercial decisions belong to the source installation and must not resume.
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

-- Retain the connection audit trail without allowing a copied worker to
-- resume an authorization created by the source database. The legacy
-- credential_received state is included for databases not yet upgraded.
UPDATE l10n_do_timbro_connection_attempt
   SET state = 'action_required',
       active_company_key = NULL,
       resume_state = NULL,
       next_attempt_at = NULL,
       lease_until = NULL,
       lease_token = NULL,
       last_error_code = 'database_neutralized',
       last_error_message = 'This connection attempt belongs to the source database and cannot be resumed.'
 WHERE state IN ('queued_create', 'pending_approval', 'approved', 'credential_received', 'cancel_requested')
    OR (state = 'action_required' AND resume_state IN (
        'queued_create', 'pending_approval', 'approved', 'credential_received', 'cancel_requested'
    ));

-- Future authority fields must be added to the explicit company
-- UPDATE above by their migration. This keeps required fields and enum
-- readiness states valid instead of guessing their shape here.

-- These config-parameter patterns cover obsolete pre-release/legacy keys;
-- current Source credentials are environment-backed and never stored here.
DELETE FROM ir_config_parameter
 WHERE key = 'l10n_do_timbro.installation_id'
    OR key LIKE 'l10n_do_timbro.connection.%'
    OR key LIKE 'l10n_do_timbro.company.%.source_credential'
    OR lower(key) LIKE '%timbro%credential%'
    OR lower(key) LIKE '%timbro%secret%'
    OR lower(key) LIKE '%timbro%token%';
