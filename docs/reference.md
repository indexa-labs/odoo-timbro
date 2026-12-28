English | [Leer en español](referencia.md) | [Back to README](../README.md)

# Timbro for Odoo: Operational Reference

Detailed reference for the 9 LGPL-3 add-ons in `indexa-labs/odoo-timbro` on Odoo 20.0.
For quickstart installation and onboarding, start at [README](../README.md).

## Module catalog

| Module | Purpose | Installed automatically |
| --- | --- | --- |
| `timbro` | Connects an Odoo company to its Timbro business: integration record, Test/Live mode, webhook setup, and database-copy detection. | When you install `l10n_do_timbro` or `payment_timbro` |
| `l10n_do_timbro` | Issues electronic invoices (e-CF) through Timbro from Invoicing. | Install manually (pulls in `timbro` and `l10n_do_fiscal`) |
| `l10n_do_timbro_pos` | Issues an e-CF for every POS sale regardless of payment method; does not require Checkout. | With `point_of_sale` and `l10n_do_timbro` (pulls in `l10n_do_pos`) |
| `l10n_do_timbro_pos_restaurant` | Keeps each guest's customer and fiscal document when splitting a restaurant table. | With `l10n_do_timbro_pos` and `pos_restaurant` |
| `l10n_do_timbro_pos_self_order` | Prints the e-CF on the Odoo self-order kiosk ticket. | With `l10n_do_timbro_pos` and `l10n_do_pos_self_order` |
| `payment_timbro` | Collects online invoice payments with Timbro Checkout and issues refunds from Odoo. Needs no e-CF. | Install manually (pulls in `timbro`) |
| `payment_timbro_invoicing` | Collects a fully invoiced accepted e-CF via Checkout and links a Credit Note (E34) on refund. | With `l10n_do_timbro` and `payment_timbro` |
| `pos_timbro` | Collects payments with a Checkout QR code at the point of sale. | With `point_of_sale` and `payment_timbro` |
| `pos_self_order_timbro` | Collects payments with a Checkout QR code on the Odoo self-order kiosk. | With `pos_timbro` and `pos_self_order` |

## What happens on install

You can install these add-ons into an existing Odoo 20.0 database that already has customers, journals, taxes, and posted entries.
There is no upgrade path from older versions of the connector.

On a new Dominican company, installation applies these defaults without overwriting existing settings:

- Sales and purchase journals that have no posted entries yet enable fiscal documents.
- A new customer invoice proposes the customer's default document type. When empty, it proposes Factura de Crédito Fiscal (`E31`) if the customer has an RNC or cédula, and Factura de Consumo (`E32`) otherwise, including foreign customers. Factura de Exportación (`E46`) is proposed only when configured as the customer's default document type. The POS applies the same rule.
- Standard chart-of-accounts taxes (18% ITBIS, 16% ITBIS, zero-rated, exempt, and legal tip) receive their e-CF invoicing indicator or additional tax code, and purchase ITBIS/ISR withholdings are flagged as withholdings.
- Odoo creates the `Consumidor final` contact with no RNC. Branch companies reuse their parent company's contact.
- The default income type is `01`.

### Installing on a database with posted entries

Odoo forbids enabling fiscal documents on a journal that already has posted entries. Installation preserves your accounting history with no retroactive e-NCFs:

- If the default sales journal already has posted entries, Odoo creates **Facturas fiscales** (code `FISC`, or `FISC2` if `FISC` exists) with fiscal documents enabled and places it first.
- Purchase journals with posted entries stay without fiscal documents. Create a new purchase journal with fiscal documents enabled to issue Comprobante de Compras (`E41`).
- POS registers whose invoice journal has posted entries switch to **Facturas fiscales** (unless configured in a foreign currency). Past sales stay unchanged.
- Unclassified sales taxes appear under **Invoicing > Configuration > Settings > Dominican Republic (DGII)** as sales taxes to classify.
- Installation stops if any Dominican POS register has an open session. Close all open sessions and install again.

## Connection, security, and multi-company

- **Key storage and Disconnect:** Odoo generates an integration key pair on the server and sends only the public key to Timbro. The private key stays in a field readable only by system administrators and is never sent to the browser. Anyone with a copy of the database can read it. Clicking **Disconnect** deletes the private key from Odoo; Timbro still lists the integration (unable to sign) until you remove it under **Settings > Integrations**.
- **HTTPS and `web.base.url`:** Timbro redirects back to Odoo's `web.base.url`, which must use HTTPS. Odoo stores `web.base.url` when an administrator signs in, so sign in over the final HTTPS URL before clicking **Connect**. If Odoo sits behind a reverse proxy, enable `proxy_mode = True`.
- **Webhooks and polling:** When `web.base.url` uses HTTPS, Odoo registers a company-specific webhook in Timbro on connect. Timbro notifies Odoo immediately when the DGII accepts or rejects an invoice and when a customer pays with Checkout. Without HTTPS (for example, on a local server), Odoo polls for status updates periodically.
- **RNC matching:** Odoo sends the company's RNC during connect, so Timbro only lets you approve the business with that RNC. If your company has no RNC yet, Odoo adopts the RNC of the business you choose in Timbro. To change a company's RNC later, click **Disconnect** first.
- **Multiple companies:** Connect each Odoo company to the Timbro business with the same RNC. Timbro settings list your other companies under **Other Companies**, each with its own **Connect** button. Links to Portal Timbro carry the company's RNC so Portal Timbro opens the matching business.
- **Readiness checklist and test e-CF:** Timbro settings display a setup checklist for each e-CF type in Test and Live modes. Odoo refreshes it when you click **Check now**, every 12 hours, and whenever Timbro reports a DGII acceptance or rejection. In Test mode, **Send a test e-CF** sends a Factura de Consumo (`E32`) to the DGII test environment and displays the response.
- **DGII exchange rates:** While the integration is active, Odoo records the DGII reference exchange rate daily for USD and EUR (when active) under **Invoicing > Configuration > Accounting > Currencies**. Existing rates for the same day are kept.
- **Conflicts with other e-CF modules:** While `l10n_do_edi`, `l10n_do_ecf_invoicing`, or `l10n_do_accounting` is installed, Odoo pauses e-CF confirmation and leaves pending documents waiting to avoid duplicate submissions. Checkout payments are not affected.

### Custom API base URL

Odoo calls `https://api.timbro.do` by default. To target another environment (such as integration staging), set the `ODOO_TIMBRO_BASE_URL` environment variable on your Odoo server. There is no UI setting:

```sh
ODOO_TIMBRO_BASE_URL=https://api.timbro.dev
```

If your environment cannot set environment variables, add `timbro_base_url` under `[options]` in `odoo.conf`. Odoo 20 logs a startup warning for the unknown option, saves it, and the Timbro module reads it. If both are set, `ODOO_TIMBRO_BASE_URL` takes precedence.

## Invoicing, POS, and online payments

- **Invoicing:** Once the integration is ready, confirming an invoice submits it to Timbro and polls for status every minute (in addition to webhooks on HTTPS). When Timbro confirms issuance, Odoo attaches the signed XML and fiscal PDF to the invoice and updates its number with the e-NCF.
- **Credit and debit notes:** Use the **Credit Note** and **Debit Note** wizards on an accepted invoice. Both prompt for the reason and modification type.
- **Line precision and rounding:** Unit prices support up to four decimal places. Timbro rounds once per tax group. Choose **Round Globally** in Invoicing settings so Odoo totals match Timbro to the cent.
- **Legal tip and withholdings:** The 10% legal tip applies in Dominican pesos (`DOP`). Comprobante de Compras (`E41`) withholds 100% of ITBIS. Professional service withholdings apply at payment time with the `15% Serv.` tax group.
- **Point of sale:** Select **Serie E (e-CF)** as the fiscal series on the POS configuration to enable `l10n_do_timbro_pos`. Each POS sale creates an Odoo invoice (using `Consumidor final` for anonymous sales) and emits its e-CF. A return creates a Credit Note (`E34`) referencing the original accepted invoice.
- **QR payments and kiosk:** With `pos_timbro`, create a **QR** payment method using provider **Timbro Checkout** and add it to the register. On the self-order kiosk, `pos_self_order_timbro` collects with that QR method and `l10n_do_timbro_pos_self_order` prints the e-CF on the ticket. Before payment, the kiosk blocks orders of `RD$ 250,000.00` or more because the DGII requires the buyer's RNC or cédula.
- **Online payments:** `payment_timbro` adds the **Timbro Checkout** payment provider using the company's existing integration. Publish it under **Invoicing > Configuration > Online Payments** to collect invoices from the Odoo customer portal. With `l10n_do_timbro` installed, `payment_timbro_invoicing` collects the accepted e-CF amount and links a Credit Note (`E34`) to refunds requested from the payment transaction.

## Copying or restoring a database

Duplicating an Odoo database or restoring it as a copy assigns a new database identifier.
Odoo detects the change, stops submissions and payments on the copy, and displays a database-copy notice with a **Connect** button so the copy can register its own integration without reusing the original key.

Before giving other people access to a copy, run both neutralization scripts:

```sh
psql "$DATABASE_URL" -f timbro/data/neutralize.sql
psql "$DATABASE_URL" -f l10n_do_timbro/data/neutralize.sql
```
