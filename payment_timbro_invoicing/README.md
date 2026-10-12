# Timbro Checkout: e-CF payments

Installs itself with `l10n_do_timbro` and `payment_timbro`. It ties Timbro
Checkout to the e-CF that Timbro issues for the same invoice.

A transaction that pays one invoice in full, once Timbro has accepted its
e-CF, asks Checkout to collect that e-CF by its id. Checkout takes the sale and
its totals from the e-CF, and collects it through one payment at a time, so
Odoo cancels the invoice's earlier open Checkout payments first. Any other
transaction is an amount-only payment, as in `payment_timbro`. Neither kind
issues its own e-CF; the invoice keeps the one that `l10n_do_timbro` issued.

When the refunded payment collected an e-CF, Odoo links the refund to the
posted credit note that reverses that invoice for the same amount, which
reconciles the refund's payment with it. Once Timbro accepts the credit note's
E34, Odoo attaches it to the Checkout refund
(`PUT /v1/refunds/{refundId}/invoice`), whichever of the two comes first.
