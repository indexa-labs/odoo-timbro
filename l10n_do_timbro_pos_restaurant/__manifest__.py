{
    "name": "Timbro POS Restaurant",
    "summary": "Issue one e-CF per check when a restaurant table splits its bill",
    "version": "20.0.1.0.0",
    "category": "Point of Sale",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://timbro.do",
    "depends": ["l10n_do_timbro_pos", "pos_restaurant"],
    "demo": ["demo/pos_config_demo.xml"],
    "assets": {
        "point_of_sale._assets_pos": [
            "l10n_do_timbro_pos_restaurant/static/src/js/split_bill_screen.js",
        ],
    },
    "auto_install": True,
    "installable": True,
    "application": False,
}
