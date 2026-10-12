-- Neutralize a copied Odoo Community 20 database before exposing it.

-- Forget the company's Timbro integration: its API key, mode, and webhook endpoint belong to the original database.
DELETE FROM timbro_integration;
