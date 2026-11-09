# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import http
from odoo.exceptions import UserError
from odoo.http import request

from ..wizards.timbro_sign_in import CALLBACK_PATH, SETTINGS_PATH


class TimbroSignIn(http.Controller):
    @http.route(CALLBACK_PATH, type="http", auth="user", methods=["GET"])
    def timbro_oauth_callback(self, state=None, code=None, iss=None, error=None, **_params):
        """Timbro sends the administrator here after they approve, or decline, the connection."""
        sign_in = request.env["timbro.sign.in"]._from_state(state)
        # A finished sign-in is deleted, so its way back is read first.
        return_path = sign_in.return_path or SETTINGS_PATH
        try:
            with request.env.cr.savepoint():
                sign_in._complete_authorization(code=code, issuer=iss, error=error)
        except UserError as failure:
            return request.render("timbro.sign_in_failed", {"message": str(failure), "return_url": return_path})
        return request.redirect(return_path)
