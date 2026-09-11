{
    "name": "Timbro Fiscal Point of Sale",
    "summary": "Dominican fiscal POS handoff through Odoo invoices and Timbro",
    "version": "19.0.2.0.0",
    "category": "Point of Sale",
    "author": "Timbro contributors",
    "license": "LGPL-3",
    "website": "https://timbro.dev",
    "depends": ["l10n_do_timbro", "point_of_sale"],
    "data": [
        "security/ir.model.access.csv",
        "data/ir_cron_data.xml",
        "views/pos_config_views.xml",
        "views/pos_payment_method_views.xml",
        "views/pos_order_views.xml",
        "views/product_template_views.xml",
    ],
    "assets": {
        "point_of_sale._assets_pos": [
            "pos_timbro/static/src/js/checkout_dialog.js",
            "pos_timbro/static/src/js/pos_timbro.js",
            "pos_timbro/static/src/xml/checkout_dialog.xml",
            "pos_timbro/static/src/xml/pos_timbro.xml",
        ],
    },
    "installable": True,
    "application": False,
}
