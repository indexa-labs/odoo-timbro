-- Neutralize a copied Odoo Community 20 database before exposing it.

-- Delete the Clave de facturación and clear the connection while retaining fiscal records.
DELETE FROM l10n_do_timbro_billing_key;

UPDATE l10n_do_timbro_webhook_binding
   SET secret = NULL, state = 'blocked', lease_token = NULL, lease_until = NULL,
       next_attempt_at = NULL, last_error_code = 'database_neutralized';

UPDATE l10n_do_timbro_webhook_receipt
   SET state = 'blocked', lease_token = NULL, lease_until = NULL,
       next_attempt_at = NULL, last_error_code = 'database_neutralized'
 WHERE state IN ('pending', 'processing');

UPDATE res_company
   SET timbro_source_connection_id = NULL,
       timbro_environment = NULL,
       timbro_database_uuid = NULL,
       timbro_connection_state = 'not_connected',
       timbro_fiscal_readiness_state = 'unknown',
       timbro_custody_readiness_state = 'unknown',
       timbro_legal_issuer_id = NULL,
       timbro_issuer_tax_id = NULL,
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
       last_error_message = 'Esta base de datos es una copia; esta factura no se envió a Timbro.',
       completed_at = NULL
 WHERE state IN ('pending', 'retry', 'processing');

-- Retain inbound evidence, but prevent incomplete work from resuming here.
UPDATE l10n_do_timbro_received_document
   SET hydration_state = 'action_required',
       next_attempt_at = NULL,
       lease_until = NULL,
       lease_token = NULL,
       last_error_code = 'database_neutralized',
       last_error_message = 'Esta base de datos es una copia; este comprobante recibido no se terminó de descargar.'
 WHERE hydration_state IN ('metadata_pending', 'artifact_pending', 'retry', 'processing');

UPDATE l10n_do_timbro_received_response_outbox
   SET state = 'blocked',
       next_attempt_at = NULL,
       lease_until = NULL,
       lease_token = NULL,
       last_error_code = 'database_neutralized',
       last_error_message = 'Esta base de datos es una copia; esta respuesta comercial no se envió a Timbro.'
 WHERE state IN ('pending', 'retry', 'processing');
