{
    "name": "POS Timbro Checkout",
    "summary": "Collect point of sale payments with a Timbro Checkout QR",
    "version": "20.0.6.0.2",
    "category": "Point of Sale",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://timbro.do",
    "depends": ["payment_timbro", "point_of_sale"],
    "assets": {
        # The self-order kiosk loads the payment terminals too, so they hold only what it can load.
        "point_of_sale.payment_terminals": [
            "pos_timbro/static/src/app/payment_timbro_checkout.js",
        ],
        "point_of_sale._assets_pos": [
            "pos_timbro/static/src/app/payment_timbro_register.js",
        ],
        "web.assets_tests": [
            "pos_timbro/static/tests/tours/**/*",
        ],
    },
    "auto_install": True,
    "installable": True,
    "application": False,
}
