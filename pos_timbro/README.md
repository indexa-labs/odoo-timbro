# Timbro Fiscal Point of Sale

`pos_timbro` is the Community Odoo 20.0 POS adapter for the existing
`l10n_do_timbro` connector. It is intentionally small: a configured POS
uses the standard customer selector, stores an ordinary Dominican sales
document choice on the POS order, and uses the company's final-consumer contact
when no buyer is selected.

The `l10n_do_pos` fiscal-family field is the route owner. This
adapter handles orders and sessions saved with the E-series family; an
independent B adapter can be installed without Timbro. Sessions and orders keep the family selected when they were
opened or created, so later configuration changes do not move a saved E sale
to another issuer.

The document type follows the customer. A customer with a Dominican RNC or
cédula gives "Fiscal credit · E31"; any other customer gives "Final consumer
· E32". The buyer identity belongs to the customer's company (its commercial
contact): a tax ID is Dominican when that company's "Identidad del comprador"
is "Dominicano" or "Contribuyente dominicano (Regímenes Especiales, E44)", or
when it is "Automático" and its country is empty or the Dominican Republic; the
browser and the server apply the same rule, and
the invoice names that company as the buyer. The type changes whenever the
customer changes, from the product or the payment screen. "Invoice type"
offers only the types valid for that customer, and E45 asks for the government
entity and the authority reference.

"Regímenes especiales · E44" appears only for a customer whose company has a
special-regime buyer identity, the same rule that offers E44 on a backend
invoice. It asks for the legal basis and the authority reference. A
"Contribuyente dominicano" needs a Dominican RNC or cédula of 9 or 11 digits; a
"Diplomático extranjero" needs their identification.
"Exportación · E46" appears only for a foreign customer and asks for the
exporter kind and the authority reference; the customer needs its foreign
identification. Before payment the register also checks the lines: every E44
line needs an exempt tax, and every E46 line needs zero-rated ITBIS with no
additional tax. The server checks the same rules again when the order syncs,
before it creates the invoice. On a phone or small tablet, "Invoice type"
is in the actions menu.

When an E-series POS order is paid, Odoo creates or reuses one company-scoped
Timbro outbox row. An invoiced order uses its native `account.move`; a consumer
sale without an individual accounting invoice uses the POS order directly.
Both paths retain one fiscal origin; no browser callback calls Timbro and POS
does not download an invoice PDF. On an E-series register, a paid ticket reads
"Factura electrónica pendiente" until the connector accepts the invoice and
retains its signed XML artifact, then "Factura electrónica emitida". A PDF
alone is not a signed fiscal document. An unpaid bill and a refund ticket
carry no fiscal line.
Staff see "Factura en proceso", "Factura emitida", "Factura sin confirmar" or
"Factura con problema"; the customer ticket reads pending for every state but
issued.

A paid sale is never refused at sync because Timbro is not ready: its invoice
waits in the outbox while the company is not connected, and is sent once it is.
While Timbro has not activated electronic invoices for the company, opening a
Timbro register warns that sales are recorded and their invoices stay pending.

Before starting a new collection, the register checks that the company is
connected and that Timbro has activated its electronic invoices, and checks its
invoice and session-closing sales journals. Cash and manual-card sales check before opening the payment
screen, adding a new tender and validating. An unavailable type shows a short
recovery message. This check needs a connection to Odoo.

An existing native electronic payment can still open the payment screen for
recovery after readiness changes. A confirmed capture can complete validation.
Adding another tender requires a fresh check, including after a partial capture.
Existing terminal requests and their recovery remain with Odoo's payment interface.

The browser receives the selected fiscal family and the anonymous customer.
The API key stays on the server.

### Connection

Checkout payments use the company's Timbro API key from `l10n_do_timbro`
(**Invoicing › Configuration › Settings › Dominican Republic (DGII)**) through the
`timbro-payments` Python SDK (`>=0.11.1,<0.12`). The key needs the Payments
capability as well as Invoices. Its prefix sets the mode: `sk_test_` for test
payments and `sk_live_` for live ones. The `timbro_base_url` server option
changes the API origin for both add-ons. POS managers cannot read or replace
the key, and the browser never receives it.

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

Before recording the sale, the server asks Checkout whether that line's payment
succeeded for its exact amount, and refuses the sale otherwise. The sale is
then issued like a cash sale. Refunds, split payments, and tips through
Checkout are not supported yet.

This slice supports E31, E32, E44, E45, and E46 ordinary sales. Every POS payment method
carries a "Forma de pago para la DGII", filled from its type when empty: cash is
1 (Efectivo), bank is 3 (Tarjeta de crédito o débito), and customer account is 4
(Venta a crédito). Any method with a form is accepted, so a manual card method
for a standalone card device works like cash. Change returned in cash is netted
into the cash allocation, and mixed tenders give one allocation per form.

A refund starts only from a sale whose invoice is issued. Otherwise the register
stops before payment with "Esta venta todavía no tiene su factura aceptada.
Espera a que esté emitida y vuelve a intentar el reembolso." A refund carries
no document type; the server derives the E34 note from the refunded sale.

The company's final-consumer contact must have no RNC or other `vat` value. POS
orders and invoices retain their selected partner as historical data if the
company later changes its final-consumer contact. A buyer selected with the
ordinary Odoo partner selector may carry its own fiscal identity. The adapter
never invents a taxpayer identifier.

Anonymous E32 sales below RD$250,000.00 need no buyer identity. At or above that
amount, converted to DOP from the order currency, the register blocks the sale
before payment with "Para ventas de RD$250,000 o más, agrega el RNC o la cédula
del cliente." The server applies the same rule at sync.

## Evidence boundary

The module tests are deterministic local Community Odoo tests with Timbro and
Checkout simulated at the HTTP layer, so they run the real SDKs. Headless-browser
tours prove that a cashier's cash sale is issued as an E32 from the order, that a
Checkout collection shows its QR and the sale is issued as an E32 once Checkout
reports the payment, and that a cancelled Checkout collection records no sale.
Server tests prove that a resynced paid E32 order is issued once, that a Checkout
line is recorded only after Checkout confirms its exact amount, and that a
declined attempt leaves the Checkout payment open with its decline. They do not
prove DGII, TesteCF, Timbro provider qualification, deployment configuration, or
production readiness.
