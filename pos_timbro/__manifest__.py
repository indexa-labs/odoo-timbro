{
    "name": "Timbro POS: punto de venta fiscal",
    "summary": "Coordina la facturación electrónica dominicana desde el POS de Odoo",
    "version": "20.0.1.2.0",
    "category": "Point of Sale",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://timbro.do",
    "depends": ["l10n_do_pos", "l10n_do_timbro", "point_of_sale"],
    "external_dependencies": {"python": ["timbro-payments>=0.10,<0.11"]},
    "data": [
        "views/pos_payment_method_views.xml",
        "views/pos_order_views.xml",
        "views/res_config_settings_views.xml",
        "views/pos_order_receipt_templates.xml",
    ],
    "assets": {
        "point_of_sale._assets_pos": [
            "pos_timbro/static/src/js/fiscal_totals.js",
            "pos_timbro/static/src/js/pos_timbro.js",
            "pos_timbro/static/src/xml/pos_timbro.xml",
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
