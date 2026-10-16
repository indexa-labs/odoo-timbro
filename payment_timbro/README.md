# Timbro Checkout Payments

Adds the **Timbro Checkout** payment provider (code `timbro`) for invoice payment
links and other online payments in Odoo 20 Community.

The provider holds no credentials. It uses the company's Timbro connection
from the `timbro` add-on, an integration or an API key, and its live or test
mode follows that connection. A
payment sends the payer to Checkout's hosted page. Odoo learns the outcome when
the payer returns, from the company's webhook, or both, and refetches the
payment from Checkout before recording it. Tips and split payments are off, so
the amount paid always matches the transaction.

The provider works without electronic invoicing. A transaction is an
amount-only payment: it declares the paid invoices' share of ITBIS, or
Checkout applies the business's tax policy when there are no invoices. With
`l10n_do_timbro` installed, `payment_timbro_invoicing` collects an invoice's
accepted e-CF instead.

Refunds use Odoo's native refund action and `POST /v1/refunds`. A refund that
Checkout cannot run automatically stays pending until Timbro reviews it.
