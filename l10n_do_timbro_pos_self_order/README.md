# Timbro POS Kiosk

`l10n_do_timbro_pos_self_order` prints the e-CF on the ticket of Odoo's
self-order kiosk. It installs by itself when `l10n_do_timbro_pos` and
`l10n_do_pos_self_order` are both installed, and it has no settings.

On an E-series register, `l10n_do_pos_self_order` invoices each paid kiosk
sale as a Factura de Consumo (E32), and Timbro issues its e-CF as it does for a
register sale. Before printing the ticket, the kiosk waits up to 20 seconds for
the DGII to accept the e-CF, as the register does. The ticket then shows the
e-NCF, the security code, and the DGII's QR code. If the DGII has not accepted
the sale by then, the ticket says that it is not valid as an invoice yet.

Odoo Community 20.0 only.
