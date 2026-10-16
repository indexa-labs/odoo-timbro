# Timbro Connection

Connects each company to its Timbro business. `l10n_do_timbro` (electronic
invoicing) and `payment_timbro` (Timbro Checkout) use this connection, so a
company that only takes online payments does not install electronic invoicing.

The connection holds the company's credential, whether it works in test or
live mode, the webhook endpoint Timbro delivers events to, and the status of
each capability that Timbro reports for the business. An administrator
connects, checks, and disconnects it in **Invoicing › Configuration › Settings
› Timbro**.

- **Connect.** The administrator signs in to Timbro, chooses the business, and
  approves (authorization code with PKCE for the public client `odoo`). Odoo
  then asks Timbro for a single-use registration token, generates an RSA key
  for the company, and registers its own machine client with
  `private_key_jwt`. The SDKs take that client as an `IntegrationCredential`.
  Timbro sends the administrator back to `/timbro/oauth/callback` on Odoo's
  HTTPS address or on a `127.0.0.1` loopback address; otherwise Odoo shows a
  device code to enter in Timbro.
- **Live mode.** An integration starts in test mode. Once an owner or
  administrator of the business approves live mode in Timbro, **Switch to live
  mode** moves it, and its live token also records e-NCF sequences.
- **API key.** A pasted `sk_test_` or `sk_live_` key still connects; its
  prefix sets the mode.

- **One connection per company.** The credential must act for the business
  with the same RNC as the company, and the RNC cannot change while the
  company is connected.
- **Secrets stay on the server.** Only the system administrators' fields hold
  the private key, the API key, and the webhook secret. Odoo never shows them
  or sends them to the browser. Disconnecting deletes them. Timbro keeps
  listing a disconnected integration, which can no longer sign a request,
  until someone removes it in Portal Timbro under **Settings › Connections**.
- **Webhook.** On an HTTPS server, connecting with an API key registers a
  webhook endpoint for the company with the events of the installed Timbro
  add-ons. Timbro does not accept webhook registration from an integration
  yet, so integrations, like servers without HTTPS, poll Timbro.
- **Copied databases.** A copy of the database does not call Timbro until an
  administrator connects it again. `data/neutralize.sql` removes the
  connections and pending sign-ins from a neutralized copy.
- **Status.** Odoo asks Timbro for the business again every 30 minutes and
  when an administrator clicks **Check now**.
- **Exchange rates.** Every six hours, Odoo records today's DGII reference rate
  for each active US dollar or euro currency, unless the company already has a
  rate for that day.

Other add-ons read the credential only through `timbro.integration._credential()`,
which returns the API key or an `IntegrationCredential`, and add their work
after a connection through `res.company._timbro_connected()`.
