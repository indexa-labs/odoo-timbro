{
    "name": "Timbro POS e-CF",
    "summary": "Issue Dominican e-CF for every sale and return at the Odoo point of sale",
    "version": "20.0.1.1.1",
    "category": "Point of Sale",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://timbro.do",
    "countries": ["do"],
    "depends": ["l10n_do_pos", "l10n_do_timbro", "point_of_sale"],
    "data": [
        "views/pos_config_views.xml",
        "views/pos_payment_method_views.xml",
        "views/pos_order_views.xml",
        "views/pos_order_receipt_templates.xml",
        "views/res_partner_views.xml",
    ],
    "assets": {
        "point_of_sale._assets_pos": [
            "l10n_do_timbro_pos/static/src/js/fiscal_totals.js",
            "l10n_do_timbro_pos/static/src/js/l10n_do_timbro_pos.js",
            "l10n_do_timbro_pos/static/src/js/receipt.js",
        ],
        "web.assets_tests": [
            "l10n_do_timbro_pos/static/tests/tours/**/*",
        ],
    },
    "uninstall_hook": "_uninstall_hook",
    # l10n_do_pos does not install itself, so it comes in as a dependency.
    "auto_install": ["l10n_do_timbro", "point_of_sale"],
    "installable": True,
    "application": False,
}
