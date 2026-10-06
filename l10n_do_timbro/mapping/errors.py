# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later


class MappingError(ValueError):
    """An Odoo document that cannot be represented as a Timbro Invoice request."""

    def __init__(self, code: str, message: str, action: str):
        super().__init__(message)
        self.code = code
        self.action = action
