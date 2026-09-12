# Timbro Fiscal Point of Sale

`pos_timbro` is the Community Odoo 19.0 POS adapter for the existing
`l10n_do_timbro` connector. It is intentionally small: a configured POS
uses the standard customer selector, stores an ordinary Dominican sales
document choice on the POS order, and sets the configured company-scoped
anonymous customer when no buyer is selected.

When a configured POS order is paid, Odoo creates exactly one `account.move`
invoice for the order. The invoice receives the selected document type and is
posted through the existing connector seam. Posting creates or reuses the
company-scoped Timbro outbox row; no browser callback calls Timbro and POS does
not download an invoice PDF. The receipt and order list show commercial paid,
fiscal pending, fiscal issued, or action required separately.

This slice supports E31, E32, and E45 ordinary sales, plus the existing cash
and payment-terminal tenders. Optional Checkout starts from a check-specific
printed QR. Odoo freezes the check before reserving the Payment, reuses the
same active URL on repeated printing, and keeps all API calls and credentials
on the server. The Payment carries product SKU, name, public description, and
an optional public HTTPS image URL. Checkout and ordinary Odoo tenders cannot
collect the same check.

Checkout accepts quantities with up to two decimal places and unit prices with
up to four. The connector rejects a line when mapping it would change either
value; harmless binary-float representation noise is normalized at that edge.

Checkout refunds are server-owned and durable:
staff use Odoo's native POS Return Products flow to create a paid `is_refund`
order with linked refund lines. Its negative `out_refund` move supplies the
exact items and taxes for an E34 note; no amount-based reversal or quantity
proration is used. Coordination links the original Payment and captured
allocations, validates and retains the exact refund amount attributed to each
allocation, preserves the provider attempt and fiscal-note outcomes separately,
and reuses stable idempotency keys while recovering an uncertain request.
Voluntary-tip lines remain outside fiscal content and cannot be issued as E34.
Restaurant/table behavior and purchasing remain in their optional bridge
modules; provider-specific browser and refund execution stay in the Gateway.

The anonymous partner must belong to the POS company (or be shared), have no
RNC or other `vat` value, and be configured before the POS is enabled. A buyer
selected with the ordinary Odoo partner selector may carry its own fiscal
identity. The adapter never invents a taxpayer identifier.

Provider success does not mean that an E34 credit note was accepted. A refund
can remain in `fiscal_pending` until the related Odoo move is accepted by the
fiscal connector; `payment_unknown`, `operator_required`, and `failed` states
direct operators to retrieve the Gateway Refund before retrying.

Anonymous E32 sales are limited to DOP 250,000; above that amount the cashier
must select an identified buyer with an RNC or cédula before payment.

## Evidence boundary

The module tests are deterministic local Community Odoo tests. They prove model
constraints, order intent validation, invoice handoff, idempotency guards, and
the pure UI contract. They do not prove DGII, TesteCF, Timbro provider
qualification, deployment configuration, or production readiness.
