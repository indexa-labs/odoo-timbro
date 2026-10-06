# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later


class Source(str):
    """English source text marked for translation, with the values its own placeholders take."""

    def __new__(cls, source: str, **params):
        text = super().__new__(cls, source)
        text.params = params
        return text


def _lt(source: str, **params) -> Source:
    # Lets Odoo extract the text; the Odoo layer translates it (`mapping_error_text`).
    return Source(source, **params)


def render(template: str, params: dict) -> str:
    """The English text of a template; marked parameter values are expanded first."""
    if not params:
        return str(template)
    values = {
        key: (str(value) % value.params if value.params else str(value)) if isinstance(value, Source) else value
        for key, value in params.items()
    }
    return str(template) % values


class MappingError(ValueError):
    """An Odoo document that cannot be represented as a Timbro Invoice request.

    `message` and `action` are untranslated templates filled by `params`; `str(error)` is the English message.
    """

    def __init__(self, code: str, message: str, action: str, **params):
        super().__init__(render(message, params))
        self.code = code
        self.message = message
        self.action = action
        self.params = params
