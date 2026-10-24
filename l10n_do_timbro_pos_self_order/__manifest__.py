{
    "name": "Timbro POS Kiosk",
    "summary": "Print the e-CF on the self-order kiosk's ticket",
    "version": "20.0.1.0.0",
    "category": "Point of Sale",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://timbro.do",
    "countries": ["do"],
    "depends": ["l10n_do_timbro_pos", "l10n_do_pos_self_order"],
    "assets": {
        "pos_self_order.assets": [
            # The ticket's DGII QR code.
            "point_of_sale/static/lib/qrcode.js",
            "l10n_do_timbro_pos/static/src/js/receipt.js",
            "l10n_do_timbro_pos_self_order/static/src/js/**/*",
        ],
    },
    "auto_install": True,
    "installable": True,
    "application": False,
}
