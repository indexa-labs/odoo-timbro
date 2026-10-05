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
cédula gives "Crédito fiscal · E31"; any other customer gives "Consumidor final
· E32". The fiscal identity belongs to the customer's company (its commercial
contact): a tax ID is Dominican when that company's fiscal identity is
"Identidad dominicana", or when it is "Según el país" and its country is empty
or the Dominican Republic; the browser and the server apply the same rule, and
the invoice names that company as the buyer. The type changes whenever the
customer changes, from the product or the payment screen. "Tipo de factura"
offers only the types valid for that customer, and E45 asks for the government
entity and the authority reference.

"Regímenes especiales · E44" appears only for a customer whose company has
"Identidad del comprador E44", the same rule that offers E44 on a backend
invoice. It asks for the legal basis and the authority reference. A
"Contribuyente dominicano" needs a Dominican RNC or cédula of 9 or 11 digits; a
"Diplomático extranjero" needs a foreign identity and its identification.
"Exportación · E46" appears only for a foreign customer and asks for the
exporter kind and the authority reference; the customer needs its foreign
identification. Before payment the register also checks the lines: every E44
line needs an exempt tax, and every E46 line needs zero-rated ITBIS with no
additional tax. The server checks the same rules again when the order syncs,
before it creates the invoice. On a phone or small tablet, "Tipo de factura"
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

A paid sale is never refused at sync because a document type is not ready: its
invoice waits in the outbox, which holds a row while its company is not
connected or its type has no ready range, and sends it after the next readiness
refresh finds the type ready. Opening a Timbro register warns about each type
it uses (E31, E32, E34 and E45) whose numbering is not ready, for example
"Todavía no puedes emitir Notas de Crédito (E34). Las ventas a Consumidor final,
con Crédito fiscal y a entidades gubernamentales sí funcionan." When no type is
ready or the company is not connected, it reads "Todavía no puedes emitir
facturas."

Before starting a new collection, the register checks its company's connection,
the selected type's numbering readiness, and its invoice and session-closing
sales journals. Cash and manual-card sales check before opening the payment
screen, adding a new tender and validating. An unavailable type shows a short
recovery message. This check needs a connection to Odoo.

An existing native electronic payment can still open the payment screen for
recovery after readiness changes. A confirmed capture can complete validation.
Adding another tender requires a fresh check, including after a partial capture.
Existing terminal requests and their recovery remain with Odoo's payment interface.

The browser receives the selected fiscal family and the anonymous customer.
The payments key stays on the server.

### Payments key

The company's secret key for Timbro Payments is used through the
`timbro-payments` Python SDK (`>=0.10,<0.11`). Only a system
administrator sets it, from **Settings → Point of Sale → Timbro Checkout →
Clave de pagos**; the pasted value is cleared from the form and stored on the
company in a field only system administrators can read. POS managers cannot read or replace
it, and no register setting chooses the host or an environment variable.

The key prefix sets the mode: `sk_test_` for test payments and `sk_live_` for
live ones. Odoo calls `https://api.timbro.do`; the `pos_timbro_origin` option
in the Odoo server configuration file overrides it. Neutralizing a database
copy deletes the key.

### Timbro Checkout payment method

Create a **Quick Pay (QR Code)** payment method with the **Timbro Checkout**
provider and add it to the register. When the cashier presses **Send**, Odoo
creates one Checkout payment for that send and shows its QR on the register and
the customer display. The register checks every pending Checkout line until
Checkout reports `succeeded`, `canceled`, or `expired`, also after a page
reload, and validates the order on success. A declined card only warns the
cashier: the payer may try another card until the payment expires. A cancel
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

The module tests are deterministic local Community Odoo tests. They prove model
constraints, order intent validation, invoice handoff, and idempotency guards.
Headless-browser tours prove that a Timbro cash sale with change posts one E32
invoice with its cash allocation and queues one fiscal document; that choosing a
customer with an RNC switches the sale to E31 and a cash and manual card payment
gives two allocations; that an anonymous RD$250,000.00 sale is blocked until a
customer with an RNC is chosen from the payment screen; that price-included
carts, including a single RD$100.00 line, are paid and sent tax-included at
Odoo's totals, while a company that rounds per line is blocked before payment
when Timbro would total the sale differently; that a missing E34 range
warns at session open while a ready E32 sale still posts; that an unavailable
E32 blocks cash collection in English on desktop and Spanish on a
phone; that a register without Timbro
shows no Timbro control; that a phone-sized register offers "Tipo de factura"
in its actions menu; and that a refund waits for the sale's invoice,
then syncs without a document type once the invoice is issued. They do not prove DGII, TesteCF, Timbro provider
qualification, deployment configuration, or production readiness.
