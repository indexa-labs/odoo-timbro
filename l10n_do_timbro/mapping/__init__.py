# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Map Odoo documents to Timbro Invoice requests. Pure Python, so tests run it without Odoo."""

from .errors import MappingError
from .requests import build_issue_request, request_source_coordinate
from .totals import (
    HELD_FOR_REVIEW_ERROR_CODES,
    TOTALS_CHECKED_DOCUMENT_TYPES,
    FiscalTotals,
    allocate_cumulatively,
    check_fiscal_totals,
    check_unit_price_precision,
    discounted_unit_price,
    exact_unit_price,
    fiscal_totals,
    net_unit_price_from_total,
    snapshot_fiscal_totals,
)
from .values import SUPPORTED_DOCUMENT_TYPES

__all__ = [
    "HELD_FOR_REVIEW_ERROR_CODES",
    "SUPPORTED_DOCUMENT_TYPES",
    "TOTALS_CHECKED_DOCUMENT_TYPES",
    "FiscalTotals",
    "MappingError",
    "allocate_cumulatively",
    "build_issue_request",
    "check_fiscal_totals",
    "check_unit_price_precision",
    "discounted_unit_price",
    "exact_unit_price",
    "fiscal_totals",
    "net_unit_price_from_total",
    "request_source_coordinate",
    "snapshot_fiscal_totals",
]
