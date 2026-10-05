{
    "name": "Timbro POS: punto de venta fiscal",
    "summary": "Coordina facturación dominicana y Checkout desde el POS de Odoo",
    "version": "20.0.1.2.0",
    "category": "Point of Sale",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://timbro.do",
    "depends": ["l10n_do_pos_base", "l10n_do_timbro", "point_of_sale"],
    "external_dependencies": {"python": ["timbro-payments>=0.10,<0.11"]},
    "data": [
        "security/ir.access.csv",
        "data/ir_cron_data.xml",
        "views/fiscal_reference_outbox_views.xml",
        "views/pos_config_views.xml",
        "views/pos_payment_method_views.xml",
        "views/pos_order_views.xml",
        "views/product_template_views.xml",
        "views/res_config_settings_views.xml",
        "views/pos_order_receipt_templates.xml",
    ],
    "assets": {
        "point_of_sale._assets_pos": [
            "pos_timbro/static/src/js/checkout_dialog.js",
            "pos_timbro/static/src/js/pos_timbro.js",
            "pos_timbro/static/src/xml/checkout_dialog.xml",
            "pos_timbro/static/src/xml/pos_timbro.xml",
        ],
        "web.assets_tests": [
            "pos_timbro/static/tests/tours/**/*",
        ],
        "web.assets_unit_tests": [
            "pos_timbro/static/tests/unit/**/*.test.js",
        ],
    },
    "uninstall_hook": "_uninstall_hook",
    "installable": True,
    "application": False,
}
