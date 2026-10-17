{
    "name": "Timbro POS e-CF",
    "summary": "Coordinates Dominican electronic invoicing from the Odoo POS",
    "version": "20.0.4.2.0",
    "category": "Point of Sale",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://timbro.do",
    "depends": ["l10n_do_pos", "l10n_do_timbro", "payment_timbro", "point_of_sale"],
    "data": [
        "views/pos_config_views.xml",
        "views/pos_payment_method_views.xml",
        "views/pos_order_views.xml",
        "views/pos_order_receipt_templates.xml",
        "views/res_partner_views.xml",
    ],
    "assets": {
        "point_of_sale._assets_pos": [
            "pos_timbro/static/src/js/fiscal_totals.js",
            "pos_timbro/static/src/js/pos_timbro.js",
        ],
        "point_of_sale.payment_terminals": [
            "pos_timbro/static/src/app/payment_timbro_checkout.js",
        ],
        "web.assets_tests": [
            "pos_timbro/static/tests/tours/**/*",
        ],
    },
    "uninstall_hook": "_uninstall_hook",
    "installable": True,
    "application": False,
}
