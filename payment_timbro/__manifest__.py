{
    "name": "Timbro Checkout: online payments",
    "summary": "Collect invoice and order payments with Timbro Checkout and refund from Odoo",
    "version": "20.0.1.0.0",
    "category": "Accounting/Payment Providers",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://timbro.do",
    "depends": ["account_payment", "l10n_do_timbro"],
    "external_dependencies": {"python": ["timbro-payments>=0.11.1,<0.12"]},
    "data": [
        "views/payment_provider_views.xml",
        "data/payment_provider_data.xml",
    ],
    "post_init_hook": "post_init_hook",
    "uninstall_hook": "uninstall_hook",
    "installable": True,
    "application": False,
}
