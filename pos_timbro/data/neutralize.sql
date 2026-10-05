-- Neutralize Timbro payments authority in a copied Odoo Community 20 database
-- after l10n_do_timbro/data/neutralize.sql.

-- Clear the payments key before exposing the copied database.
UPDATE res_company SET timbro_payments_key = NULL;
