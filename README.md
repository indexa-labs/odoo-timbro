<p>
  <a href="https://timbro.do">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="docs/assets/wordmark-on-dark.svg">
      <source media="(prefers-color-scheme: light)" srcset="docs/assets/wordmark-on-light.svg">
      <img alt="Timbro" src="docs/assets/wordmark-on-light.svg" width="180">
    </picture>
  </a>
</p>

English | [Leer en español](README.es.md)

# Timbro for Odoo

Official [Timbro](https://timbro.do) add-ons for [Odoo 20](https://github.com/odoo/odoo) (Community and Enterprise).
[Timbro](https://timbro.do) is a Dominican Republic platform for DGII electronic invoicing (e-CF) and online or QR payments (Timbro Checkout).
These add-ons require a Timbro account in [Portal Timbro](https://app.timbro.do) and connect your Odoo database to it ([Timbro documentation](https://timbro.do/en/docs)).

## Which repository do you need?

| What you want | Repositories to install |
| --- | --- |
| Use Odoo in the Dominican Republic independently, with no Timbro account (B-series NCFs, taxes, 607/608 reports in Community, and 606 enhancements in Enterprise) | [indexa-labs/odoo-dominicana](https://github.com/indexa-labs/odoo-dominicana) only |
| Issue DGII electronic invoices (e-CF) with Timbro | Both [indexa-labs/odoo-dominicana](https://github.com/indexa-labs/odoo-dominicana) and `indexa-labs/odoo-timbro` |
| Collect online or POS QR payments with Timbro Checkout only (no e-CF) | `indexa-labs/odoo-timbro` only |

## Choose what to install

You only need to install one or two top-level add-ons. Odoo automatically installs the supporting modules and bridges that match your database.

| Your goal | Add-on to install | Installed with it automatically |
| --- | --- | --- |
| Electronic invoicing (e-CF) | **Timbro e-CF Invoicing** (`l10n_do_timbro`) | `timbro`, `l10n_do_fiscal`, and matching POS/kiosk/restaurant e-CF bridges |
| Timbro Checkout payments (no e-CF) | **Timbro Checkout Payments** (`payment_timbro`) | `timbro`, and matching POS/kiosk QR bridges |
| Electronic invoicing and Timbro Checkout | Install both `l10n_do_timbro` and `payment_timbro` | Everything above, plus `payment_timbro_invoicing` |

See the [full module catalog](docs/reference.md#module-catalog) for all 9 add-ons and their exact auto-install rules.

## Requirements

- **Odoo 20.0** (Community or Enterprise).
- **Odoo.sh or a self-hosted server.** Odoo Online does not support third-party add-ons that contain Python code.
- **A Timbro account** at [Portal Timbro](https://app.timbro.do). Every new business starts in Test mode, where invoices have no fiscal value and card payments use no real money.

## Install

### On Odoo.sh

1. Add `https://github.com/indexa-labs/odoo-timbro.git` (branch `20.0`) as a Git submodule in your Odoo.sh repository.
   If you will issue e-CF invoices, also add `https://github.com/indexa-labs/odoo-dominicana.git` (branch `20.0`).
   Branch `20.0` tracks the latest Odoo 20 release; for repeatable deployments, pin a release tag (from GitHub Releases) on both submodules.
2. Add `timbro-sdk[integration]>=0.1.0,<0.2` (or `-r odoo-timbro/requirements.txt`) to your Odoo.sh repository's root `requirements.txt`.
   Odoo.sh reads Python dependencies from the project root `requirements.txt`, not automatically from submodule folders.
3. Push your branch to Odoo.sh.
4. Update the Apps list and install **Timbro e-CF Invoicing** (`l10n_do_timbro`), **Timbro Checkout Payments** (`payment_timbro`), or both.

### On a self-hosted server

1. Clone branch `20.0` (or check out a release tag for repeatable deployments) into your add-ons directory. Skip `odoo-dominicana` if you only use Timbro Checkout without e-CF.

   ```sh
   git clone --branch 20.0 https://github.com/indexa-labs/odoo-dominicana.git /mnt/extra-addons/odoo-dominicana
   git clone --branch 20.0 https://github.com/indexa-labs/odoo-timbro.git /mnt/extra-addons/odoo-timbro
   ```

2. Install the Timbro Python SDKs from PyPI into your Odoo server's Python environment:

   ```sh
   pip install -r /mnt/extra-addons/odoo-timbro/requirements.txt
   ```

3. Add both directories to `addons_path` in `odoo.conf` and restart Odoo.
   Odoo blocks installation until every required Python package is installed and names any missing package.
4. Turn on developer mode, click **Update Apps List**, and install **Timbro e-CF Invoicing** (`l10n_do_timbro`), **Timbro Checkout Payments** (`payment_timbro`), or both.

## Connect your business

Each Odoo company connects to its matching Timbro business (same RNC) through one integration.
That single integration handles both e-CF invoicing and Timbro Checkout payments.

1. Open [Portal Timbro](https://app.timbro.do), confirm your business, and upload your digital certificate. Upload the certificate only in Timbro, never in Odoo.
2. In Odoo, open **Invoicing > Configuration > Settings > Timbro** and click **Connect**. Sign in to Timbro and approve the business for your company's RNC.
   Timbro redirects you back to Odoo in **Test mode**.
3. When Odoo shows **Ready to invoice**, confirm a test invoice. If you only collect with Checkout, publish the **Timbro Checkout** payment provider instead.
4. When you are ready for **Live mode**, enable live invoicing for the integration in Portal Timbro under **Settings > Integrations**.
   Return to Odoo, click **Switch to live mode**, and register your e-NCF sequence from the setup checklist.

## Go further

- [Operational reference (English)](docs/reference.md): Full 9-module catalog, existing databases with posted entries, multi-company setup, HTTPS and webhooks, `ODOO_TIMBRO_BASE_URL`, rounding/withholding/kiosk rules, and database copies (`neutralize.sql`).
- [Referencia operativa (español)](docs/referencia.md): The same reference in Spanish.
- [Guía de configuración (español)](docs/guia-de-configuracion.md): Step-by-step Dominican DGII onboarding, monthly reports, and daily operations.
- [Timbro documentation](https://timbro.do/en/docs) and [Portal Timbro](https://app.timbro.do).

## Support

This repository publishes tagged releases for Odoo 20.0.
If you find a bug or want to propose a fix, open an issue at <https://github.com/indexa-labs/odoo-timbro/issues> or email [hola@timbro.do](mailto:hola@timbro.do).
Include your Odoo version, the add-on version, and steps to reproduce the issue.

## License

LGPL-3.0-or-later. See [LICENSE](LICENSE).
