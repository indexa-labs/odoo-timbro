{
    "name": "Timbro Checkout Payments",
    "summary": "Collect invoice and order payments with Timbro Checkout and refund from Odoo",
    "version": "20.0.2.0.1",
    "category": "Accounting/Payment Providers",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://timbro.do",
    "depends": ["account_payment", "timbro"],
    "external_dependencies": {"python": ["timbro-payments[integration]>=0.21.0,<0.22"]},
    "data": [
        "views/payment_provider_views.xml",
        "data/payment_provider_data.xml",
    ],
    "post_init_hook": "post_init_hook",
    "uninstall_hook": "uninstall_hook",
    "installable": True,
    "application": False,
}
