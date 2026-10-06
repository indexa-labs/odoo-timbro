# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import http
from odoo.http import request

RETURN_ROUTE = "/payment/timbro/return"


class TimbroCheckoutController(http.Controller):
    @http.route(RETURN_ROUTE, type="http", auth="public", methods=["GET"])
    def timbro_checkout_return(self, reference=None, **_kwargs):
        """The payer comes back from Checkout's page: refetch the payment, then show its status."""
        tx = (
            request.env["payment.transaction"]
            .sudo()
            .search([("provider_code", "=", "timbro"), ("reference", "=", reference or "")], limit=1)
        )
        tx._timbro_refresh()
        return request.redirect("/payment/status")
