# Timbro Checkout Payments

Adds the **Timbro Checkout** payment provider (code `timbro`) for invoice payment
links and other online payments in Odoo 20 Community. Install it when you collect
online payments with Timbro Checkout; Odoo installs the `timbro` add-on with it.

The provider holds no credentials. It uses the company's Timbro connection from
the `timbro` add-on, and its live or test mode follows that integration. A
payment sends the payer to Checkout's hosted page. Odoo learns the outcome when
the payer returns, from the company's webhook, or both, and refetches the
payment from Checkout before recording it. Tips and split payments are off, so
the amount paid always matches the transaction.

Connecting a company to Timbro publishes its Timbro Checkout provider, in test
mode as well; switching between test and live mode keeps the administrator's
choice. Payers see the provider only while Timbro lets the company collect in
its mode: the integration is connected, the database is not a copy, and Timbro
reports payments as active. The provider form shows that status. For a company
in the Dominican Republic that uses pesos, Odoo's payment onboarding names
Timbro Checkout, and its **Connect** buttons sign in to Timbro or, once the
company is connected, publish the provider.

The provider works without electronic invoicing. A transaction is an
amount-only payment: it declares the paid invoices' share of ITBIS, or
Checkout applies the business's tax policy when there are no invoices. With
`l10n_do_timbro` installed, `payment_timbro_invoicing` collects an invoice's
accepted e-CF instead.

Refunds use Odoo's native refund action and `POST /v1/refunds`. A refund that
Checkout cannot run automatically stays pending until Timbro reviews it.
