# Timbro Checkout: online payments

Adds the **Timbro Checkout** payment provider (code `timbro`) for invoice payment
links and other online payments in Odoo 20 Community.

The provider holds no credentials. It uses the company's Timbro API key from
`l10n_do_timbro`, and its live or test mode follows that key's prefix. A
payment sends the payer to Checkout's hosted page. Odoo learns the outcome when
the payer returns, from the company's webhook, or both, and refetches the
payment from Checkout before recording it. Tips and split payments are off, so
the amount paid always matches the transaction.

A transaction that pays one invoice in full, once Timbro has accepted its
e-CF, asks Checkout to collect that e-CF by its id. Checkout takes the sale and
its totals from the e-CF, and collects it through one payment at a time, so
Odoo cancels the invoice's earlier open Checkout payments first. Any other
transaction, such as a partial payment, several invoices, or an invoice whose
e-CF is still pending, is an amount-only payment: it declares the invoices'
share of ITBIS, or Checkout applies the business's tax policy when there are
no invoices. Neither kind issues its own e-CF; the invoice keeps the one that
`l10n_do_timbro` issued.

Refunds use Odoo's native refund action and `POST /v1/refunds`. A refund that
Checkout cannot run automatically stays pending until Timbro reviews it. When
the refunded payment collected an e-CF, Odoo links the refund to the posted
credit note that reverses that invoice for the same amount, which reconciles
the refund's payment with it. Once Timbro accepts the credit note's E34, Odoo
attaches it to the Checkout refund (`PUT /v1/refunds/{refundId}/invoice`),
whichever of the two comes first.
