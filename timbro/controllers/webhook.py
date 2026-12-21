# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import http
from odoo.http import request
from timbro_sdk import EVENT_SHAPES
from timbro_sdk.webhooks import WebhookVerificationError, verify


class TimbroWebhook(http.Controller):
    @http.route(
        "/timbro/webhook/<string:token>",
        type="http",
        auth="public",
        methods=["POST"],
        csrf=False,
        save_session=False,
    )
    def timbro_webhook(self, token):
        integration = request.env["timbro.integration"].sudo().search([("webhook_token", "=", token)], limit=1)
        if not integration:
            return request.make_response("", status=404)
        try:
            event = verify(
                body=request.httprequest.get_data(),
                headers=request.httprequest.headers,
                secret=integration.webhook_secret,
                event_shapes=EVENT_SHAPES,
            )
        except (WebhookVerificationError, TypeError, ValueError):
            return request.make_response("", status=400)
        integration.company_id._timbro_handle_webhook_event(event)
        return request.make_response("", status=204)
