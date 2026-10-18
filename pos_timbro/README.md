# Timbro Fiscal Point of Sale

`pos_timbro` is the Community Odoo 20.0 POS adapter for the existing
`l10n_do_timbro` connector. Every E-series sale is an ordinary Odoo invoice,
as in the Argentinian and Peruvian registers: the connector issues its e-CF
from the invoice, like any other invoice.

Install it on the Odoo Community 20.0 database you already use. The install is
refused while a Dominican register has an open session; close the sessions and
install again. Registers move to the fiscal sales journal that
`l10n_do_fiscal` creates when their journal has posted entries, and sales
already paid are not changed. There is no upgrade path from earlier builds of
these add-ons.

The `l10n_do_pos` fiscal-family field is the route owner. This
adapter handles orders and sessions saved with the E-series family; an
independent B adapter can be installed without Timbro. Sessions and orders keep the family selected when they were
opened or created, so later configuration changes do not move a saved E sale
to another issuer. New registers of a Dominican company start with the E-series
family once the company is connected to Timbro, and with B before that.

### Choosing the fiscal document

Every sale starts with the company's final consumer as a "Factura de Consumo · E32". The
Invoice button is on and locked, because every sale is invoiced; an anonymous
sale is invoiced to the final consumer.

Beside it, the payment screen shows the fiscal document, for example
"Factura de Consumo · E32". Tapping it offers the documents the customer can
receive. With the final consumer it offers all of them: Factura de Consumo E32, Factura de Crédito Fiscal E31, Comprobante Gubernamental E45, Comprobante para Regímenes Especiales E44, and Comprobante para Exportaciones E46. Choosing one
other than the Factura de Consumo opens the customer list; search by RNC, cédula, or name,
and the document applies once a customer is chosen. A 9- or 11-digit search
fills a new customer's tax ID.
The list also offers taxpayers from the public taxpayer directory that are not
customers yet; tapping one adds and selects the customer. The lookup is
advisory: Timbro verifies the buyer again when it issues the e-CF.

Choosing a customer applies their "Default Fiscal Document". When it is empty,
a customer with a Dominican RNC or cédula gets "Factura de Crédito Fiscal · E31", and
anyone else, including a customer abroad such as a tourist, gets "Factura de Consumo · E32". "Comprobante para Exportaciones · E46" is offered to a customer abroad, and proposed only when
their default fiscal document is the Comprobante para Exportaciones. The
back-office invoice proposes the same document from the same rule: a tax ID is
Dominican unless the customer's company is abroad or its "Buyer Identity" says
so, and a cédula recorded as an identifier counts as the RNC of a natural
person. The invoice names that company as the buyer.

"Comprobante Gubernamental · E45" uses the customer's "Government Entity" and sends "DGII
RNC" and the customer's RNC as the authority reference. When the entity is
missing, the register asks for it once and saves it on the customer. "Comprobante para Regímenes Especiales · E44" is offered only to a customer whose buyer identity is a special
regime; it asks for the legal basis and the authority reference. A "Dominican
Taxpayer" needs a valid RNC or cédula, and a "Foreign Diplomat" needs their
identification. "Comprobante para Exportaciones · E46" asks for the exporter type and the authority
reference, and the customer needs its foreign identification.

Before taking money, the register checks the customer: a fiscal credit or
government invoice needs a valid RNC or cédula, and a government invoice needs
the entity. When something is missing, it explains what and opens the
customer's details. It also checks the lines: every E44 line needs an exempt
tax, and every E46 line needs zero-rated ITBIS with no additional tax. The
server checks the same rules again when the order syncs, before it creates the
invoice.

### Invoice and ticket

When an E-series POS order is paid, Odoo creates its invoice in the same sync,
and the connector queues the e-CF once in its outbox. No browser callback
calls Timbro, and the register does not download the invoice PDF. After
payment, the register waits up to 20 seconds for the DGII to accept the e-CF.
Once the connector accepts the invoice and retains its signed XML artifact, the
ticket prints its fiscal fields in Spanish whatever the cashier's language.
Its header carries the issuer's legal name, trade name, RNC, and address, the
document name, the e-NCF and its sequence expiry, the modified e-NCF and the
modification in words on an E34 return, the issue date, and the buyer's legal
name and RNC, all as the signed XML states them. An exempt line starts with
"E", and the footer carries the DGII QR, the security code, and the signature
date. Until then it reads "Este recibo todavía no es válido como factura.", and
a reprint or a return reloads the sale first. A PDF alone is not a signed
fiscal document. An unpaid bill carries no fiscal line.
Staff see "Factura en proceso", "Factura emitida", "Factura sin confirmar" or
"Factura con problema".

The ticket does not yet print three things the DGII requires on a printed
e-CF: the issuer's municipality and province, each line's ITBIS, and the
totals by their DGII names (Subtotal Gravado, Subtotal Exento, and Total
ITBIS). Its totals are those of Odoo's own ticket.

The register's "Enviar recibo" email for an E-series sale attaches the receipt
image only until the DGII accepts the e-CF, never Odoo's own invoice PDF.
After acceptance it also attaches the PDF that Timbro archived, unless Timbro
delivers the e-CF itself, which it does only when the company lets Timbro send
and the buyer on the invoice has an email address. A walk-in buyer who types an
address at the register has none on the invoice, so that email carries the PDF.

The register keeps selling while Timbro is not ready and while it is offline.
A paid sale is never refused because of Timbro: its invoice waits in the outbox
and is sent once the company is connected, and its ticket says it is not valid
as an invoice until the DGII accepts the e-CF. When the company is not connected
or Timbro has not activated its electronic invoices, opening a Timbro register
warns that sales are recorded and their invoices stay pending. When Timbro is
active but cannot issue some of the invoice types a register uses yet (E31, E32,
E44, E45, E46, or the E34 used for returns), the opening warning names those
types by their DGII names, and the register keeps selling. If Timbro refuses
an invoice before activation, the invoice shows that it needs action.

Existing terminal requests and their recovery remain with Odoo's payment interface.

The browser receives the selected fiscal family and the final consumer.
The Timbro credential stays on the server.

### Connection

Checkout payments use the company's Timbro connection from the `timbro`
add-on (**Invoicing › Configuration › Settings › Timbro**) through the
`timbro-payments` Python SDK (`>=0.19.1,<0.20`). An integration holds the
payments and refunds scopes of its mode: test payments in test mode and live
ones once the business approves live mode. The `timbro_base_url` server
option changes the API origin for both add-ons. POS managers cannot read or
replace the credential, and the browser never receives it.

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
carries a "DGII Payment Form", filled from its type when empty: cash is
1 (Efectivo), bank is 3 (Tarjeta de crédito o débito), and customer account is 4
(Venta a crédito). Any method with a form is accepted, so a manual card method
for a standalone card device works like cash. Change returned in cash is netted
into the cash allocation, and mixed tenders give one allocation per form.

A refund starts only from a sale whose invoice is issued. Otherwise the register
stops before payment with "Esta venta todavía no tiene su factura aceptada.
Espera a que esté emitida y vuelve a intentar el reembolso." The return is
invoiced too: its native credit note becomes the E34 of the accepted original
invoice.

The company's final-consumer contact must have no RNC or other `vat` value. POS
orders and invoices retain their selected partner as historical data if the
company later changes its final-consumer contact. A buyer selected with the
ordinary Odoo partner selector may carry its own fiscal identity. The adapter
never invents a taxpayer identifier.

Anonymous E32 sales whose total is below RD$250,000.00 need no buyer identity,
as the DGII e-CF format sets. At or above that total, converted to DOP from the
order currency, the buyer needs a valid RNC or cédula, or a customer abroad
needs their identification; otherwise the register blocks the sale
before payment with "Para ventas de RD$250,000 o más, agrega el RNC o la cédula
del cliente." The server applies the same rule at sync.

## Evidence boundary

The module tests are deterministic local Community Odoo tests with Timbro and
Checkout simulated at the HTTP layer, so they run the real SDKs. Headless-browser
tours prove that a cashier's cash sale is invoiced to the final consumer and
issued as an E32, that the fiscal document button finds an RNC customer for an
E31 and an E45 with the government entity saved on the customer, that a return
of the E32 is issued as an E34 credit note, that a 9-digit search fills a new
customer's tax ID, that a mistyped RNC opens the customer's details before
payment, that a Checkout collection shows its QR and the sale is issued once
Checkout reports the payment, and that a cancelled Checkout collection records
no sale. Server tests prove that a resynced paid sale is invoiced and issued
once and that its return is an E34, that a Checkout line is recorded only after
Checkout confirms its exact amount, and that a declined attempt leaves the
Checkout payment open with its decline. They do not prove DGII, TesteCF, Timbro
provider qualification, deployment configuration, or production readiness.
