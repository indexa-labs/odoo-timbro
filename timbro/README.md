# Timbro Connection

Connects each company to its Timbro business. `l10n_do_timbro` (electronic
invoicing) and `payment_timbro` (Timbro Checkout) use this connection, so a
company that only takes online payments does not install electronic invoicing.

The connection holds the company's integration with Timbro, whether it works in
test or live mode, the webhook endpoint Timbro delivers events to, and the
status of each capability that Timbro reports for the business. An
administrator connects, checks, and disconnects it in **Invoicing ›
Configuration › Settings › Timbro**.

- **Connect.** The administrator signs in to Timbro and approves the business
  with the company's RNC, which the sign-in names, so Timbro offers no other
  (authorization code with PKCE for the public client `odoo`). Odoo
  then asks Timbro for a single-use registration token, generates an RSA key
  for the company, and registers its own machine client with
  `private_key_jwt`. The SDKs take that client as an `IntegrationCredential`.
  Timbro sends the administrator back to `/timbro/oauth/callback` on Odoo's
  HTTPS address or on a `127.0.0.1` loopback address, so Odoo connects only
  from one of them. The callback then returns the administrator to the Odoo
  page where the sign-in started, such as the settings or the Dominican setup
  page of `l10n_do_timbro`.
- **Live mode.** An integration starts in test mode. Once an owner or
  administrator of the business approves live mode in Portal Timbro, **Switch
  to live mode** moves it, and its live token also records e-NCF sequences.
  Every Portal Timbro link Odoo shows names the company's RNC, so Portal opens
  that business.
- **One connection per company.** Each company connects to the business with
  its RNC, and the settings list the administrator's other companies, each with
  its own **Connect**. The business must have the same RNC as the company, and the RNC
  cannot change while the company is connected. A company without an RNC names
  none, so the administrator chooses the business and the company takes its
  RNC. With electronic invoicing installed,
  the company's missing details are filled from what the business declared in
  Timbro, as `l10n_do_fiscal` describes.
- **Revoked approval.** When Timbro stops accepting the integration's key,
  because someone removed it in Timbro or its approval expired, Odoo holds its
  work and asks an administrator to connect again.
- **Secrets stay on the server.** Only the system administrators' fields hold
  the private key and the webhook secret. Odoo never shows them or sends them
  to the browser. Disconnecting deletes them. Timbro keeps listing a
  disconnected integration, which can no longer sign a request, until someone
  removes it in Portal Timbro under **Settings › Integrations**.
- **Webhook.** On an HTTPS server, connecting registers a webhook endpoint for
  the company with the events of the installed Timbro add-ons. Without HTTPS,
  the add-ons poll Timbro.
- **Copied databases.** A copy of the database never calls Timbro with the
  original's key; an administrator connects it again, which registers a new
  integration. `data/neutralize.sql` removes the integrations, their keys, and
  pending sign-ins from a neutralized copy.
- **Status.** Odoo asks Timbro for the business again every 30 minutes and
  when an administrator clicks **Check now**.
- **Exchange rates.** Every six hours, Odoo records today's DGII reference rate
  for each active US dollar or euro currency, unless the company already has a
  rate for that day.

Other add-ons call Timbro only through `res.company._timbro_client()` (or
`_timbro_payments_client()` in `payment_timbro`), which signs with the
integration's `IntegrationCredential`, and resume their work after a
connection through `res.company._timbro_connected()`.
