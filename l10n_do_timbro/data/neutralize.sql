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
       timbro_readiness_message = NULL,
       timbro_last_checked_at = NULL;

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

-- Future stored credential fields must be added to the explicit company
-- UPDATE above by their migration. This keeps required fields and enum
-- readiness states valid instead of guessing their shape here.

-- A future credential stored in ir.config_parameter is a usable authority
-- reference even when its value is encrypted or write-only in the UI.
DELETE FROM ir_config_parameter
 WHERE lower(key) LIKE '%timbro%credential%'
    OR lower(key) LIKE '%timbro%secret%'
    OR lower(key) LIKE '%timbro%token%';
