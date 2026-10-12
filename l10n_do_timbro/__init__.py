# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from . import models, wizards


def _uninstall_hook(env):
    env["ir.module.module"]._timbro_assert_no_base_retained_history()
