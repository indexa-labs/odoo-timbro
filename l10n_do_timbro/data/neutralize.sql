-- Neutralize a copied Odoo Community 20 database before exposing it.

-- Retain outbound work for audit, but prevent it from running in this copy. The timbro add-on clears the
-- connection itself.
UPDATE l10n_do_timbro_outbox
   SET state = 'blocked',
       next_attempt_at = NULL,
       lease_until = NULL,
       last_error_code = 'database_neutralized',
       last_error_message = 'Esta base de datos es una copia; esta factura no se envió a Timbro.',
       completed_at = NULL
 WHERE state IN ('pending', 'retry', 'processing');
