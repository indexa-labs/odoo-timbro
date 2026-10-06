-- Neutralize a copied Odoo Community 20 database before exposing it.

-- Clear the Timbro API key and the connection while retaining fiscal records.
UPDATE res_company
   SET timbro_api_key = NULL,
       timbro_mode = NULL,
       timbro_database_uuid = NULL,
       timbro_connection_state = 'not_connected',
       timbro_invoices_status = NULL,
       timbro_payments_status = NULL,
       timbro_unready_document_codes = NULL,
       timbro_status_message = NULL,
       timbro_last_checked_at = NULL,
       timbro_webhook_endpoint_id = NULL,
       timbro_webhook_secret = NULL,
       timbro_webhook_token = NULL;

-- Retain outbound work for audit, but prevent it from running in this copy.
UPDATE l10n_do_timbro_outbox
   SET state = 'blocked',
       next_attempt_at = NULL,
       lease_until = NULL,
       last_error_code = 'database_neutralized',
       last_error_message = 'Esta base de datos es una copia; esta factura no se envió a Timbro.',
       completed_at = NULL
 WHERE state IN ('pending', 'retry', 'processing');
