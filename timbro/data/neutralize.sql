-- Neutralize a copied Odoo Community 20 database before exposing it.

-- Forget the company's Timbro integration: its API key or integration key, mode, and webhook endpoint belong
-- to the original database.
DELETE FROM timbro_integration;
DELETE FROM timbro_sign_in;
