# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import http
from odoo.http import request
from timbro_invoices import WebhookVerificationError

from ..models.webhook_verification import MAX_WEBHOOK_BYTES


class TimbroWebhookController(http.Controller):
    @http.route(
        "/timbro/webhook/<string:token>",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
        max_content_length=MAX_WEBHOOK_BYTES,
    )
    def receive(self, token):
        binding = request.env["l10n_do_timbro.webhook_binding"].sudo().search([("token", "=", token)], limit=1)
        if not binding:
            return http.Response(status=404)
        if binding.state != "active" or not binding._is_current():
            return http.Response(status=503)
        length = request.httprequest.content_length
        if length is not None and length > MAX_WEBHOOK_BYTES:
            return http.Response(status=413)
        body = request.httprequest.get_data(cache=False)
        if len(body) > MAX_WEBHOOK_BYTES:
            return http.Response(status=413)
        try:
            binding._receive(body, request.httprequest.headers)
        except WebhookVerificationError:
            return http.Response(status=400)
        return http.Response(status=204)
