# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Remove the obsolete single-allocation projection from pre-release databases."""


def migrate(cr, version):
    cr.execute(
        """ALTER TABLE pos_timbro_checkout_refund
             DROP COLUMN IF EXISTS allocation_id"""
    )
