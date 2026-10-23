# POS Timbro Checkout

`pos_timbro` adds Timbro Checkout to the Odoo 20.0 Community point of sale as a
Quick Pay (QR Code) payment method, the way `pos_stripe` adds Stripe. It
depends on `point_of_sale` and `payment_timbro` and installs by itself when
both are installed.

It does not issue e-CF. With `l10n_do_timbro_pos` installed, a sale paid with
Checkout is invoiced and issued like a cash sale, and the method's "DGII
Payment Form" declares it on the e-CF.

### Connection

Checkout payments use the company's Timbro connection from the `timbro`
add-on (**Invoicing › Configuration › Settings › Timbro**) through the
`timbro-payments` Python SDK (`>=0.21.0,<0.22`). An integration holds the
payments and refunds scopes of its mode: test payments in test mode and live
ones once the business approves live mode. The `ODOO_TIMBRO_BASE_URL`
environment variable, or the `timbro_base_url` server option, changes the API
origin. POS managers cannot read or replace the
credential, and the browser never receives it.

### Timbro Checkout payment method

Create a **Quick Pay (QR Code)** payment method with the **Timbro Checkout**
provider and add it to the register. When the cashier presses **Send**, Odoo
creates one Checkout payment for that send, valid for 10 minutes, and shows its
QR on the register and the customer display. The register checks every pending
Checkout line every two seconds until Checkout reports `succeeded`, `canceled`,
or `expired`, also after a page reload, and at once when the company's webhook
reports the payment. It validates the order on success. A declined card leaves the payment
open: the register shows the decline message once per attempt and keeps the QR
live, so the payer may try another card until the payment expires. A cancel
waits for Checkout to confirm it; if the payer already paid, the line completes.

When a new Checkout method has no journal, it uses the same company's Timbro
payment provider journal and its provider-specific outstanding account. An
explicit journal or `default_journal_id` remains in effect; existing Checkout
methods are not rewritten. For Dominican companies, configure the Timbro
provider with the card-receipts journal.

Before recording the sale, the server asks Checkout whether that line's payment
succeeded for its exact amount, and refuses the sale otherwise. Refunds, split
payments, and tips through Checkout are not supported yet.

## Evidence boundary

The module tests are deterministic local Community Odoo tests with Checkout
simulated at the HTTP layer, so they run the real SDK, on a register with no
fiscal series. Headless-browser tours prove that a Checkout collection shows
its QR and the sale is recorded once Checkout reports the payment, and that a
cancelled Checkout collection records no sale. A server test proves that a
Checkout line is recorded only after Checkout confirms its exact amount, and
that a declined attempt leaves the Checkout payment open with its decline.
They do not prove Timbro provider qualification, deployment configuration, or
production readiness.
