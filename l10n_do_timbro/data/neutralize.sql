-- Neutralize a copied Odoo Community 20 database before exposing it.

-- Clear the Clave de facturación and the connection while retaining fiscal records.
UPDATE res_company
   SET timbro_billing_key = NULL,
       timbro_source_connection_id = NULL,
       timbro_environment = NULL,
       timbro_database_uuid = NULL,
       timbro_connection_state = 'not_connected',
       timbro_fiscal_readiness_state = 'unknown',
       timbro_custody_readiness_state = 'unknown',
       timbro_legal_issuer_id = NULL,
       timbro_issuer_tax_id = NULL,
       timbro_readiness_message = NULL,
       timbro_last_checked_at = NULL;

-- Retain outbound work for audit, but prevent it from running in this copy.
UPDATE l10n_do_timbro_outbox
   SET state = 'blocked',
       next_attempt_at = NULL,
       lease_until = NULL,
       lease_token = NULL,
       last_error_code = 'database_neutralized',
       last_error_message = 'Esta base de datos es una copia; esta factura no se envió a Timbro.',
       completed_at = NULL
 WHERE state IN ('pending', 'retry', 'processing');
