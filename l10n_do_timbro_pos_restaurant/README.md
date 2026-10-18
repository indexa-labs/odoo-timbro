# Timbro POS Restaurant

`l10n_do_timbro_pos_restaurant` makes bill splitting at a restaurant table work
with Timbro e-CF. It installs by itself when `l10n_do_timbro_pos` and
`pos_restaurant` are both installed, and it has no settings.

When the cashier splits a check from a table, Odoo's native split flow creates
a second order. This add-on copies the first check's customer and fiscal
document to the new check: Factura de Consumo E32, Factura de Crédito Fiscal E31, Comprobante Gubernamental E45, Comprobante para Regímenes Especiales E44, or Comprobante para Exportaciones E46, with the entity, legal basis, exporter,
and authority reference that document asked for.

Each check is its own sale and its own invoice. Before taking payment, the
cashier can change the customer or the fiscal document of any check on the
payment screen, so one table can end with, for example, a fiscal credit
invoice for the company that pays one check and a consumer invoice for the
rest. Timbro issues one e-CF per paid check.

Only registers set to E-series e-CF are affected. A B-series register keeps
Odoo's own behavior.

Odoo Community 20.0 only.
