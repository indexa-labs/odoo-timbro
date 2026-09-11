-- Timbro Checkout copied-database neutralization for Odoo Community 19.
-- Run after l10n_do_timbro/data/neutralize.sql when pos_timbro is installed.

-- Checkout collection authority is environment-backed. A copied database
-- must not reuse the source API origin, merchant account, or secret variable
-- name even when the destination host exposes the same environment.
UPDATE pos_config
   SET checkout_enabled = FALSE,
       checkout_api_origin = NULL,
       checkout_merchant_account_id = NULL,
       checkout_api_credential_env = NULL
 WHERE checkout_enabled
    OR checkout_api_origin IS NOT NULL
    OR checkout_merchant_account_id IS NOT NULL
    OR checkout_api_credential_env IS NOT NULL;

-- Keep captured allocations and audit projections, but prevent every
-- incomplete collection from resuming or unlocking without source evidence.
UPDATE pos_timbro_checkout_attempt
   SET state = 'blocked',
       lease_until = NULL,
       locked = TRUE,
       last_error_code = 'database_neutralized',
       last_error_message = 'Checkout work was blocked while neutralizing a copied database.',
       action = 'Reconnect Checkout and reconcile this payment from the source installation.'
 WHERE state IN ('reserved', 'creating', 'collecting', 'reconciling', 'releasing', 'failed');

-- Fiscal-reference callbacks retain their accepted identity for audit but a
-- copied database must never send the callback to the source Checkout tenant.
UPDATE pos_timbro_fiscal_reference_outbox
   SET state = 'blocked',
       next_attempt_at = NULL,
       lease_until = NULL,
       lease_token = NULL,
       last_error_code = 'database_neutralized',
       last_error_message = 'Checkout fiscal-reference delivery was blocked while neutralizing a copied database.',
       completed_at = NULL
 WHERE state IN ('pending', 'retry', 'processing');

-- Refund rows keep payment and fiscal evidence, while every nonterminal row is
-- fenced from provider or fiscal callbacks in the copied installation.
UPDATE pos_timbro_checkout_refund
   SET state = 'blocked',
       lease_until = NULL,
       last_error_code = 'database_neutralized',
       last_error_message = 'Checkout refund work was blocked while neutralizing a copied database.',
       action = 'Reconnect Checkout and create new refund work for this installation if required.',
       completed_at = NULL
 WHERE state NOT IN ('completed', 'payment_declined', 'blocked');
