-- Timbro copied-database neutralization for Odoo Community 19.
-- Run this against a disposable restore before exposing the copy. It keeps
-- invoices, fiscal identities, audit rows, and ir.attachment bytes intact.
BEGIN;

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

-- Future stored credential fields must not survive a copy. Nullable fields are
-- cleared and a required text field receives an empty value, which is not a
-- usable secret or reference. Activation/readiness fields are explicit above;
-- their future migrations must extend this script with their valid terminal
-- value rather than guessing an enum value here.
DO $$
DECLARE
    column_name text;
    nullable text;
    data_type text;
BEGIN
    FOR column_name, nullable, data_type IN
        SELECT c.column_name, c.is_nullable, c.data_type
          FROM information_schema.columns c
         WHERE c.table_schema = current_schema()
           AND c.table_name = 'res_company'
           AND c.column_name ~ '^timbro_'
           AND c.column_name ~ '(credential|secret|token)'
    LOOP
        IF nullable = 'YES' THEN
            EXECUTE format('UPDATE res_company SET %I = NULL', column_name);
        ELSIF data_type IN ('character varying', 'character', 'text') THEN
            EXECUTE format('UPDATE res_company SET %I = %L', column_name, '');
        END IF;
    END LOOP;
END;
$$;

-- A future credential stored in ir.config_parameter is a usable authority
-- reference even when its value is encrypted or write-only in the UI.
DELETE FROM ir_config_parameter
 WHERE lower(key) LIKE '%timbro%credential%'
    OR lower(key) LIKE '%timbro%secret%'
    OR lower(key) LIKE '%timbro%token%';

COMMIT;
