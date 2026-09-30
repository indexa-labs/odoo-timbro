# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models
from odoo.exceptions import ValidationError

from .checkout_mapping import is_explicit_public_https_url


class ProductTemplate(models.Model):
    _inherit = "product.template"

    timbro_checkout_image_url = fields.Char(
        string="Imagen pública para Checkout Timbro",
        copy=False,
        help=(
            "URL HTTPS pública de la imagen que verá el cliente en Checkout. "
            "No use /web/image ni una URL que requiera iniciar sesión."
        ),
    )

    @api.constrains("timbro_checkout_image_url")
    def _check_timbro_checkout_image_url(self):
        for product in self.filtered("timbro_checkout_image_url"):
            if not is_explicit_public_https_url(product.timbro_checkout_image_url):
                raise ValidationError(
                    self.env._(
                        "La imagen de Checkout debe usar una URL HTTPS pública, "
                        "sin credenciales ni una dirección local."
                    )
                )
