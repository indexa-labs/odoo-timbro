# Timbro Connection

Connects each company to its Timbro business. `l10n_do_timbro` (electronic
invoicing) and `payment_timbro` (Timbro Checkout) use this connection, so a
company that only takes online payments does not install electronic invoicing.

The connection holds the company's API key, whether it works in test or live
mode (the key's prefix sets it), the webhook endpoint Timbro delivers events
to, and the status of each capability that Timbro reports for the business. An
administrator connects, checks, and disconnects it in **Invoicing ›
Configuration › Settings › Timbro**.

- **One connection per company.** The key must belong to the business with the
  same RNC as the company, and the RNC cannot change while the company is
  connected.
- **Secrets stay on the server.** Only the system administrators' fields hold
  the API key and the webhook secret. Odoo never shows the key again or sends
  it to the browser.
- **Webhook.** On an HTTPS server, connecting registers a webhook endpoint for
  the company with the events of the installed Timbro add-ons. Without HTTPS,
  the add-ons poll Timbro.
- **Copied databases.** A copy of the database does not call Timbro until an
  administrator connects it with a key of its own. `data/neutralize.sql` removes
  the connections from a neutralized copy.
- **Status.** Odoo asks Timbro for the business again every 30 minutes and
  when an administrator clicks **Check now**.
- **Exchange rates.** Every six hours, Odoo records today's DGII reference rate
  for each active US dollar or euro currency, unless the company already has a
  rate for that day.

Other add-ons read the key only through `timbro.integration._credential()`.
