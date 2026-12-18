{
    "name": "Timbro Checkout Kiosk",
    "summary": "Collect self-order kiosk payments with a Timbro Checkout QR",
    "version": "20.0.1.0.1",
    "category": "Point of Sale",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://timbro.do",
    "depends": ["pos_online_payment_self_order", "pos_self_order", "pos_timbro"],
    "assets": {
        "pos_self_order.assets": [
            # The QR the customer scans.
            "point_of_sale/static/lib/qrcode.js",
            "pos_self_order_timbro/static/src/**/*",
        ],
        "pos_self_order.assets_tests": [
            "pos_self_order_timbro/static/tests/tours/**/*",
        ],
    },
    "auto_install": True,
    "installable": True,
    "application": False,
}
