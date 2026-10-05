# Timbro Fiscal Point of Sale

`pos_timbro` is the Community Odoo 20.0 POS adapter for the existing
`l10n_do_timbro` connector. It is intentionally small: a configured POS
uses the standard customer selector, stores an ordinary Dominican sales
document choice on the POS order, and uses the company's final-consumer contact
when no buyer is selected.

The shared `l10n_do_pos_base` fiscal-family field is the route owner. This
adapter handles orders and sessions saved with the E-series family; an
independent B adapter can be installed without Timbro. Sessions and orders keep the family selected when they were
opened or created, so later configuration changes do not move a saved E sale
to another issuer.
New Checkout captures require the E-series family; an existing saved E attempt
continues to reconcile from its own retained route.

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
before it creates the invoice. "Cobrar con QR" is hidden for E44 and E46
because Checkout's payer flow issues only consumer, fiscal credit and
government invoices. On a phone or small tablet, "Tipo de factura" and "Cobrar
con QR" are in the actions menu.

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
screen, adding a new tender and validating; Checkout checks before reserving a QR and
before creating a Payment. An unavailable type shows a short recovery message.
This check needs a connection to Odoo. An already reserved Checkout attempt
still resumes after readiness changes. Before creating a Payment, Odoo looks it
up by its payment reference, so a lost creation response is recovered instead
of charging twice. Checkout offers only invoice types currently ready for that
company.

An existing native electronic payment can still open the payment screen for
recovery after readiness changes. A confirmed capture can complete validation.
Adding another tender requires a fresh check, including after a partial capture.
Existing terminal requests and their recovery remain with Odoo's payment interface.

The browser receives the selected fiscal family, the anonymous customer and
the Checkout settings it needs. The merchant account and the payments key stay
on the server.

### Payments key

Checkout calls Timbro Payments through the `timbro-payments` Python SDK
(`>=0.10,<0.11`) with the company's secret payments key. Only a system
administrator sets it, from **Settings → Point of Sale → Timbro Checkout →
Clave de pagos**; the pasted value is cleared from the form and stored per
company in a model without access rights. POS managers cannot read or replace
it, and no register setting chooses the host or an environment variable.

The key prefix sets the mode: `sk_test_` for test payments and `sk_live_` for
live ones. Each attempt keeps the mode it started with, and Odoo refuses a
Payment whose `isLiveMode` disagrees with it. Odoo calls
`https://api.timbro.do`; the `pos_timbro_origin` option in the Odoo server
configuration file overrides it. A register shows Checkout as "Requiere
acción" until the key is present, including after upgrading from a version
that read the key from a server environment variable. Neutralizing a database
copy deletes the key.

When Timbro refuses a payment or refund request (HTTP 400, 409 or 422), the
row moves to "Solicitud no aceptada": the request never took effect, recovery
stops retrying it, and the cashier can collect again. A provider decline stays
"Rechazado". An unknown outcome, a rejected key (401) and a key without the
needed permission (403) keep the row recoverable, each with its own message.

On upgrade, the adapter preserves E-series route evidence from saved POS
orders, sessions, invoices, and fiscal outbox records even if a register's old
Timbro switch was later disabled. An unclassified Checkout attempt or
conflicting saved B/E route stops the upgrade for review; it is never silently
assigned to a new issuer.

This slice supports E31, E32, E44, E45, and E46 ordinary sales. Every POS payment method
carries a "Forma de pago para la DGII", filled from its type when empty: cash is
1 (Efectivo), bank is 3 (Tarjeta de crédito o débito), and customer account is 4
(Venta a crédito). Any method with a form is accepted, so a manual card method
for a standalone card device works like cash. Change returned in cash is netted
into the cash allocation, and mixed tenders give one allocation per form.
Optional Checkout ("Cobrar con QR") starts from a
check-specific QR printed on the bill. Odoo freezes the check before reserving the Payment, reuses the
same active URL on repeated printing, and keeps all API calls and credentials
on the server. The Payment carries product SKU, name, public description, and
an optional public HTTPS image URL. Checkout and ordinary Odoo tenders cannot
collect the same check.

Checkout accepts quantities with up to two decimal places and unit prices with
up to four. The connector rejects a line when mapping it would change either
value; harmless binary-float representation noise is normalized at that edge.

A refund starts only from a sale whose invoice is issued. Otherwise the register
stops before payment with "Esta venta todavía no tiene su factura aceptada.
Espera a que esté emitida y vuelve a intentar el reembolso." A refund carries
no document type; the server derives the E34 note from the refunded sale. The
QR payment method is offered only when refunding a sale paid by QR.

Checkout refunds are server-owned and durable:
staff use Odoo's native POS Return Products flow to create a paid `is_refund`
order with linked refund lines. Its negative `out_refund` move supplies the
exact items and taxes for an E34 note; no amount-based reversal or quantity
proration is used. Coordination links the original Payment and captured
allocations, validates and retains the exact refund amount attributed to each
allocation, preserves the provider attempt and fiscal-note outcomes separately,
and recovers an uncertain request by its refund reference before repeating it.
Voluntary-tip lines remain outside fiscal content and cannot be issued as E34.
Restaurant/table behavior and purchasing remain in their optional bridge
modules; provider-specific browser and refund execution stay in the Gateway.

The company's final-consumer contact must have no RNC or other `vat` value. POS
orders and invoices retain their selected partner as historical data if the
company later changes its final-consumer contact. A buyer selected with the
ordinary Odoo partner selector may carry its own fiscal identity. The adapter
never invents a taxpayer identifier.

Provider success does not mean that an E34 credit note was accepted. A refund
can remain in `fiscal_pending` until the related Odoo move is accepted by the
fiscal connector; `payment_unknown`, `operator_required`, and `failed` states
direct operators to retrieve the Gateway Refund before retrying.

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
and gets no QR collection when Timbro would total the sale differently; that a missing E34 range
warns at session open while a ready E32 sale still posts; that an unavailable
E32 blocks both cash and QR collection in English on desktop and Spanish on a
phone; that a register without Timbro
shows no Timbro control; that the QR dialog reserves, prints, and cancels
against an in-process fake; that a phone-sized register offers both Timbro
actions in its actions menu; and that a refund waits for the sale's invoice,
then syncs without a document type once the invoice is issued. They do not prove DGII, TesteCF, Timbro provider
qualification, deployment configuration, or production readiness.
