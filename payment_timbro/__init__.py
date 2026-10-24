# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo.addons import payment

from . import controllers, models


def post_init_hook(env):
    payment.setup_provider(env, "timbro")
    env["payment.provider"].search([("code", "=", "timbro")])._timbro_sync_mode()
    env["timbro.integration"].search([]).company_id._timbro_checkout_providers()._timbro_publish()


def uninstall_hook(env):
    payment.reset_payment_provider(env, "timbro")
