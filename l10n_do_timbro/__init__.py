# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from . import controllers, models, wizards


def _post_init_hook(env):
    env["res.company"].search([])._timbro_apply_presets()


def _uninstall_hook(env):
    env["ir.module.module"]._timbro_assert_no_base_retained_history()
