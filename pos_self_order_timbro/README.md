# Timbro Checkout Kiosk

`pos_self_order_timbro` lets a customer pay at Odoo's self-order kiosk with a
Timbro Checkout QR. It installs by itself when `pos_self_order` and
`pos_timbro` are both installed, and it has no settings: add the register's
**Timbro Checkout** payment method to the kiosk. The kiosk does not show an
online payment method that collects with Timbro Checkout, because the customer
already pays with Checkout through the QR.

When the customer taps **Pay**, the server creates one Checkout payment for the
order's total as the server priced it, never for an amount the kiosk sends, and
the kiosk shows its QR. The payment uses the register's reference, so Checkout's
webhook alerts only that kiosk's session, and it expires after 10 minutes.

The server records the sale only once Checkout reports that the payment
succeeded. It hears it from Checkout's webhook, which records the sale even if
the kiosk has moved on, or from the kiosk, which asks every two seconds. The
kiosk then shows its confirmation page and prints its ticket. A declined card
leaves the QR open, and the kiosk shows the decline message so the customer can
try another card. An expired or canceled QR records nothing, and the kiosk
offers to try again.

**Back** cancels the QR. If the customer already paid it, the sale is recorded
instead. Showing a new QR for the same order first cancels the previous one, so
the customer never has two QRs to pay. The kiosk cannot report a Checkout
payment itself: the server ignores a Checkout line in the kiosk's order.

If Odoo cannot record a sale that Checkout's webhook confirmed, it posts the
reason on the order, so the business sees that the customer paid.

Odoo Community 20.0 only.
