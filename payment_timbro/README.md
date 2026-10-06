# Timbro Checkout: online payments

Adds the **Timbro Checkout** payment provider (code `timbro`) for invoice payment
links and other online payments in Odoo 20 Community.

The provider holds no credentials. It uses the company's Timbro API key from
`l10n_do_timbro`, and its live or test mode follows that key's prefix. A
payment sends the payer to Checkout's hosted page. Odoo learns the outcome when
the payer returns, from the company's webhook, or both, and refetches the
payment from Checkout before recording it. When the transaction pays invoices,
the payment declares their share of ITBIS; otherwise Checkout applies the
business's tax policy. Tips and split payments are off, so the amount paid
always matches the transaction.

Refunds use Odoo's native refund action and `POST /v1/refunds`. A refund that
Checkout cannot run automatically stays pending until Timbro reviews it.

Amount-only Checkout payments never issue their own e-CF; the invoice keeps the
e-CF that `l10n_do_timbro` issued.
