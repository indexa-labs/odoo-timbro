# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Validate mapped InvoiceRequest dicts against the installed timbro-sdk Draft 2020-12 JSON Schema."""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any


class InvalidInvoiceRequest(ValueError):
    """Raised when an InvoiceRequest does not satisfy the bundled timbro-sdk schema."""


def _find_schema_path() -> Path:
    import timbro_sdk

    candidate = Path(timbro_sdk.__file__).parent / "_generated" / "invoice_request.schema.json"
    if not candidate.is_file():
        raise RuntimeError(f"Installed timbro-sdk wheel is missing bundled schema: {candidate}")
    return candidate


@cache
def _jsonschema_validator() -> Any:
    import regex
    from jsonschema import Draft202012Validator, ValidationError, validators

    schema_path = _find_schema_path()

    def _unicode_pattern(validator: Any, pattern: str, instance: object, _schema: dict[str, Any]):
        if isinstance(instance, str) and regex.search(pattern, instance) is None:
            yield ValidationError("does not match the pattern")

    schema = json.loads(schema_path.read_text("utf-8"))
    validator_cls = validators.extend(Draft202012Validator, {"pattern": _unicode_pattern})
    return validator_cls(schema, format_checker=Draft202012Validator.FORMAT_CHECKER)


def validate_invoice_request(request: object) -> None:
    """Validate `request` against the installed timbro-sdk `invoice_request.schema.json`."""
    validator = _jsonschema_validator()
    errors = list(validator.iter_errors(request))
    if errors:
        paths = ", ".join("/" + "/".join(str(part) for part in err.absolute_path) for err in errors)
        raise InvalidInvoiceRequest(f"The Invoice request is invalid at {paths}")
