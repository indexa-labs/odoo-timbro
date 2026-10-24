# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import http
from odoo.addons.pos_self_order.controllers.orders import PosSelfOrderController
from werkzeug.exceptions import Forbidden, NotFound

from ..models.pos_order import PAID_STATES


class PosSelfOrderTimbroController(PosSelfOrderController):
    """The kiosk's Checkout QR: each route checks the kiosk's token and the order's own token."""

    @http.route("/pos-self-order/timbro/payment", auth="public", type="jsonrpc", website=True)
    def timbro_kiosk_payment(self, access_token, order_id, order_access_token, payment_method_id):
        pos_config, order = self._timbro_kiosk_order(access_token, order_id, order_access_token)
        method = pos_config.payment_method_ids.filtered(
            lambda method: method.id == payment_method_id and method.payment_provider == "timbro"
        )
        if not method:
            raise NotFound()
        return self._timbro_kiosk_result(pos_config, order, {"paid": False, **order._timbro_kiosk_show_qr(method)})

    @http.route("/pos-self-order/timbro/payment-status", auth="public", type="jsonrpc", website=True)
    def timbro_kiosk_payment_status(self, access_token, order_id, order_access_token):
        pos_config, order = self._timbro_kiosk_order(access_token, order_id, order_access_token)
        return self._timbro_kiosk_result(pos_config, order, order._timbro_kiosk_check_qr())

    @http.route("/pos-self-order/timbro/cancel", auth="public", type="jsonrpc", website=True)
    def timbro_kiosk_cancel(self, access_token, order_id, order_access_token):
        pos_config, order = self._timbro_kiosk_order(access_token, order_id, order_access_token)
        if not order._timbro_kiosk_lock():
            return {"closed": False, "paid": False}
        order._timbro_kiosk_close_qr()
        result = {"closed": not order._timbro_kiosk_pending(), "paid": order.state in PAID_STATES}
        return self._timbro_kiosk_result(pos_config, order, result)

    def _timbro_kiosk_result(self, pos_config, order, result):
        # A paid order goes to the kiosk's confirmation page even when the bus did not reach it.
        return {**result, "order": self._generate_return_values(order, pos_config)} if result["paid"] else result

    def _timbro_kiosk_order(self, access_token, order_id, order_access_token):
        pos_config = self._verify_pos_config(access_token)
        if pos_config.self_ordering_mode != "kiosk":
            raise Forbidden()
        return pos_config, self._verify_pos_order(pos_config, order_id, order_access_token)
