# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

"""Pure Odoo POS to Timbro Checkout request and projection mapping."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation
from ipaddress import ip_address
from urllib.parse import urlparse


class CheckoutMappingError(ValueError):
    """A Checkout command or returned resource violates the connector contract."""

    def __init__(self, code: str, message: str, action: str):
        super().__init__(message)
        self.code = code
        self.action = action


DOCUMENT_TYPES = {"31": "fiscal_credit", "32": "consumer", "45": "government"}
CHECKOUT_TYPES = frozenset(DOCUMENT_TYPES.values())
GOVERNMENT_ENTITY_KINDS = frozenset(
    {
        "central_government",
        "decentralized_or_autonomous",
        "social_security",
        "other_noncommercial_government",
    }
)
TAX_TREATMENTS = {"itbis_18", "itbis_16", "zero_rated", "exempt", "non_billable"}
UNITS = {"unit", "kilogram", "litre", "metre", "piece"}
PAYMENT_STATUSES = {
    "requires_customer_action",
    "processing",
    "partially_authorized",
    "authorized",
    "capturing",
    "releasing",
    "partially_paid",
    "verifying",
    "succeeded",
    "declined",
    "canceled",
    "expired",
}
MONEY_PATTERN = re.compile(r"^(0|[1-9][0-9]{0,15})(?:\.([0-9]{1,6}))?$")
FOREIGN_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{0,19}$")
CARD_PAYMENT_KINDS = frozenset({"card", "google_pay", "apple_pay"})


def _error(code: str, message: str, action: str) -> CheckoutMappingError:
    return CheckoutMappingError(code, message, action)


def _bounded_text(value, name: str, maximum: int) -> str:
    text = str(value or "")
    if text != text.strip() or not text or len(text) > maximum:
        raise _error(
            "checkout_text_invalid",
            f"{name} must contain 1 to {maximum} characters without surrounding whitespace",
            f"Correct {name} before preparing the payment link.",
        )
    return text


def is_explicit_public_https_url(value) -> bool:
    try:
        parsed = urlparse(value or "")
        host = parsed.hostname
    except ValueError:
        return False
    if (
        parsed.scheme != "https"
        or not parsed.netloc
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or host.lower() == "localhost"
        or host.lower().endswith(".local")
    ):
        return False
    try:
        address = ip_address(host)
    except ValueError:
        return True
    return not (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_unspecified
    )


def _decimal(value, name: str, places: int = 2, *, positive: bool = False) -> str:
    raw = str(value)
    match = MONEY_PATTERN.fullmatch(raw)
    if not match:
        raise _error(
            "checkout_decimal_invalid",
            f"{name} is not an unsigned decimal with at most {places} decimal places",
            f"Recalculate {name} in Odoo and try again.",
        )
    try:
        number = Decimal(raw)
    except InvalidOperation as exc:
        raise _error(
            "checkout_decimal_invalid",
            f"{name} is not a decimal",
            f"Recalculate {name} in Odoo and try again.",
        ) from exc
    if positive and number <= 0:
        raise _error(
            "checkout_decimal_invalid",
            f"{name} must be greater than zero",
            f"Correct {name} before preparing the payment link.",
        )
    fraction = match.group(2) or ""
    if len(fraction) > places:
        raise _error(
            "checkout_decimal_precision",
            f"{name} has more than {places} decimal places",
            f"Round {name} with the Odoo currency before preparing the payment link.",
        )
    return format(number.quantize(Decimal(1).scaleb(-places)), "f")


def _quantity(value, name: str) -> str:
    raw = _bounded_text(value, name, 32)
    match = MONEY_PATTERN.fullmatch(raw)
    if not match or len(match.group(2) or "") > 2 or Decimal(raw) <= 0:
        raise _error(
            "checkout_quantity_invalid",
            f"{name} must be a positive decimal with at most two decimal places",
            f"Correct {name} before preparing the payment link.",
        )
    return raw


def _source(source: dict) -> dict:
    if not isinstance(source, dict):
        raise _error(
            "checkout_source_invalid",
            "The Checkout source identity is missing",
            "Synchronize the POS order and prepare the payment link again.",
        )
    return {
        "id": _bounded_text(source.get("id"), "source.id", 256),
        "version": _bounded_text(source.get("version"), "source.version", 128),
    }


def dgii_payment_method_for_summary(summary) -> str:
    """Project Checkout's captured method into one DGII payment-table code."""
    if summary is None:
        return "8"
    if not isinstance(summary, dict):
        raise _error(
            "checkout_payment_method_invalid",
            "Checkout returned an invalid captured payment method",
            "Keep the check locked and retrieve the Payment again.",
        )
    kind = summary.get("kind")
    if kind not in CARD_PAYMENT_KINDS:
        raise _error(
            "checkout_payment_method_unknown",
            "Checkout returned an unknown captured payment method",
            "Update the connector before issuing the fiscal document.",
        )
    allowed_keys = {"kind", "brand", "last4"} if kind == "card" else {"kind"}
    if set(summary) - allowed_keys:
        raise _error(
            "checkout_payment_method_invalid",
            "Checkout returned unsupported captured payment method fields",
            "Keep the check locked and retrieve the Payment again.",
        )
    if kind == "card":
        brand = summary.get("brand")
        last4 = summary.get("last4")
        if brand is not None and (not isinstance(brand, str) or not brand or len(brand) > 32):
            raise _error(
                "checkout_payment_method_invalid",
                "Checkout returned an invalid card brand",
                "Keep the check locked and retrieve the Payment again.",
            )
        if last4 is not None and not re.fullmatch(r"[0-9]{4}", str(last4)):
            raise _error(
                "checkout_payment_method_invalid",
                "Checkout returned invalid card last-four digits",
                "Keep the check locked and retrieve the Payment again.",
            )
    return "3"


def _buyer(snapshot: dict) -> dict:
    buyer = snapshot.get("buyer") or {"kind": "anonymous"}
    if buyer.get("kind") == "anonymous":
        return {"kind": "anonymous"}
    if buyer.get("identity_kind") == "domestic":
        tax_id = re.sub(r"[- ]", "", str(buyer.get("tax_id") or ""))
        if not re.fullmatch(r"[0-9]{9}(?:[0-9]{2})?", tax_id):
            raise _error(
                "checkout_buyer_invalid",
                "The domestic buyer does not have a valid RNC or cedula",
                "Correct the customer's fiscal identity or let the payer select it in Checkout.",
            )
        return {"identityKind": "domestic", "taxId": tax_id}
    if buyer.get("identity_kind") == "foreign":
        foreign_id = _bounded_text(buyer.get("foreign_id"), "buyer foreign ID", 20)
        if not FOREIGN_ID_PATTERN.fullmatch(foreign_id):
            raise _error(
                "checkout_buyer_invalid",
                "The foreign buyer ID contains unsupported characters",
                "Use letters, numbers, dots, underscores, slashes, or hyphens.",
            )
        result = {
            "identityKind": "foreign",
            "foreignId": foreign_id,
            "legalName": _bounded_text(buyer.get("legal_name"), "buyer legal name", 256),
        }
        for source_key, target_key, maximum in (
            ("address", "address", 100),
            ("contact_name", "contactName", 80),
            ("email", "email", 80),
        ):
            if buyer.get(source_key):
                result[target_key] = _bounded_text(buyer[source_key], f"buyer {source_key.replace('_', ' ')}", maximum)
        return result
    raise _error(
        "checkout_buyer_invalid",
        "The initial Checkout buyer kind is unsupported",
        "Use an anonymous, domestic, or foreign buyer.",
    )


def _product(value: dict | None) -> dict | None:
    if not value:
        return None
    result = {"id": _bounded_text(value.get("id"), "product ID", 128)}
    for source_key, target_key, maximum in (
        ("sku", "sku", 128),
        ("name", "name", 256),
        ("description", "description", 500),
        ("image_url", "imageUrl", 2048),
    ):
        if value.get(source_key):
            result[target_key] = _bounded_text(value[source_key], f"product {source_key.replace('_', ' ')}", maximum)
    image_url = result.get("imageUrl")
    if image_url and not is_explicit_public_https_url(image_url):
        raise _error(
            "checkout_product_image_invalid",
            "A Checkout product image must use an explicit public HTTPS URL",
            "Publish the image through an approved HTTPS origin or leave the image URL empty.",
        )
    return result


def _item(value: dict) -> dict:
    tax_kind = value.get("tax_kind")
    if tax_kind not in TAX_TREATMENTS:
        raise _error(
            "checkout_tax_treatment_invalid",
            "A POS item is missing its explicit Timbro tax treatment",
            "Classify the Odoo tax before preparing the payment link.",
        )
    unit = value.get("unit") or "unit"
    if unit not in UNITS:
        raise _error(
            "checkout_unit_invalid",
            f"Checkout does not support the {unit!r} unit",
            "Map the Odoo unit to a supported Checkout presentation unit.",
        )
    item = {
        "id": _bounded_text(value.get("id"), "sale item ID", 128),
        "description": _bounded_text(value.get("description"), "sale item description", 80),
        "quantity": _quantity(value.get("quantity"), "sale item quantity"),
        "unit": unit,
        "unitPrice": _decimal(value.get("unit_price"), "sale item unit price", places=4),
        "kind": value.get("item_kind") or "good",
        "tax": {"kind": tax_kind, "included": bool(value.get("tax_included", True))},
    }
    if item["kind"] not in {"good", "service"}:
        raise _error(
            "checkout_item_kind_invalid",
            "A Checkout item must be a good or service",
            "Classify the Odoo product before preparing the payment link.",
        )
    product = _product(value.get("product"))
    if product:
        item["product"] = product
    if value.get("legal_tip"):
        if tax_kind == "non_billable":
            raise _error(
                "checkout_legal_tip_invalid",
                "A non-billable item cannot be eligible for legal tip",
                "Correct the item's tax or legal-tip configuration.",
            )
        item["legalTip"] = {"applied": True}
    if value.get("group"):
        item["group"] = _bounded_text(value["group"], "sale item group", 64)
    return item


def canonical_sale_sha256(sale: dict) -> str:
    encoded = json.dumps(sale, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(encoded).hexdigest()


def payment_reference_for_source(source: dict) -> str:
    """Return the Payments API identity for one immutable Odoo source coordinate."""
    coordinate = _source(source)
    encoded = json.dumps(
        {"id": coordinate["id"], "version": coordinate["version"]},
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    return "source_" + hashlib.sha256(encoded).hexdigest()


def build_checkout_payment_request(
    snapshot: dict,
    *,
    merchant_account_id: str | None = None,
    allow_splits: bool = True,
    allow_tips: bool = True,
) -> dict:
    """Build one immutable Checkout payment from a reserved POS check snapshot."""
    source = _source(snapshot.get("source"))
    currency = _bounded_text(snapshot.get("currency"), "sale currency", 3)
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise _error(
            "checkout_currency_invalid",
            "The Checkout currency is not an ISO 4217 alphabetic code",
            "Correct the POS currency before preparing the payment link.",
        )
    items = [_item(item) for item in snapshot.get("items") or []]
    if not items:
        raise _error(
            "checkout_sale_empty",
            "A Checkout payment needs at least one sale item",
            "Add a product to the check before preparing the payment link.",
        )
    totals = snapshot.get("totals") or {}
    net = _decimal(totals.get("net"), "sale net total")
    tax = _decimal(totals.get("tax"), "sale tax total")
    legal_tip = _decimal(totals.get("legal_tip", "0"), "sale legal-tip total")
    non_billable = _decimal(totals.get("non_billable", "0"), "non-billable total")
    total = _decimal(totals.get("total"), "sale total", positive=True)
    if Decimal(total) != sum(
        (Decimal(net), Decimal(tax), Decimal(legal_tip), Decimal(non_billable)),
        Decimal("0"),
    ):
        raise _error(
            "checkout_sale_total_conflict",
            "The Checkout payable total does not equal its fiscal and non-billable parts",
            "Recalculate the Odoo order before preparing the payment link.",
        )
    sale = {
        "kind": "itemized",
        "reference": _bounded_text(snapshot.get("reference"), "sale reference", 128),
        "currency": currency,
        "items": items,
        "totals": {
            "net": net,
            "tax": tax,
            "legalTip": legal_tip,
            "total": total,
        },
    }
    code = str(snapshot.get("document_type") or "32")
    document_type = DOCUMENT_TYPES.get(code)
    if document_type is None:
        raise _error(
            "checkout_document_type_invalid",
            f"E{code} is not available in the payer Checkout flow",
            "Use E31, E32, or E45 for Checkout, or collect with an Odoo tender.",
        )
    invoicing = {
        "type": document_type,
        "mode": "externally_coordinated",
        "buyer": _buyer(snapshot),
        "allowedTypes": sorted(CHECKOUT_TYPES),
        "isTypeLocked": False,
        "isBuyerLocked": False,
    }
    if document_type == "government":
        entity_kind = snapshot.get("government_entity_kind")
        authority = snapshot.get("government_authority_reference")
        if entity_kind not in GOVERNMENT_ENTITY_KINDS or not authority:
            raise _error(
                "checkout_government_eligibility_missing",
                "A government Checkout requires an explicit entity classification and authority reference",
                "Complete both government eligibility fields before preparing the payment link.",
            )
        invoicing["governmentEligibility"] = {
            "entityKind": entity_kind,
            "authorityReference": _bounded_text(authority, "government authority reference", 128),
        }
    request = {
        "paymentReference": payment_reference_for_source(source),
        "saleReference": sale["reference"],
        "source": source,
        "currency": currency,
        "items": items,
        "expectedTotals": {
            "net": net,
            "tax": tax,
            "legalTip": legal_tip,
            "total": total,
        },
        "invoicing": invoicing,
        "serviceLabel": _bounded_text(snapshot.get("service_label"), "service label", 24),
        "checkoutDisplay": {"mode": "itemized"},
        "checkoutPreferences": {"splits": bool(allow_splits), "tips": bool(allow_tips)},
    }
    if merchant_account_id:
        request["merchantAccountId"] = _bounded_text(merchant_account_id, "Checkout merchant account ID", 128)
    return request


def migrate_persisted_payment_request(request: dict, sale_snapshot: dict) -> dict:
    """Convert a reserved pre-Payments command without changing its sale snapshot."""
    if not isinstance(request, dict) or not isinstance(sale_snapshot, dict):
        raise _error(
            "checkout_request_migration_invalid",
            "The reserved Checkout command cannot be migrated safely",
            "Keep the POS check locked and reconcile its stored Payment command.",
        )
    source = _source(request.get("source"))
    sale = sale_snapshot
    if sale.get("kind") != "itemized" or not isinstance(sale.get("items"), list):
        raise _error(
            "checkout_request_migration_invalid",
            "The stored Checkout sale is not an itemized POS snapshot",
            "Keep the POS check locked and reconcile its stored sale snapshot.",
        )
    # Keep a Payment identity that was already persisted with the old key.
    # Older pre-Payments requests without one still get the source-derived ID.
    payment_reference = request.get("paymentReference") or request.get("reference")
    if payment_reference:
        payment_reference = _bounded_text(payment_reference, "Payment reference", 128)
    else:
        payment_reference = payment_reference_for_source(source)
    migrated = {
        "paymentReference": payment_reference,
        "saleReference": _bounded_text(sale.get("reference"), "sale reference", 128),
        "source": source,
        "currency": _bounded_text(sale.get("currency"), "sale currency", 3),
        "items": sale["items"],
        "expectedTotals": sale.get("totals"),
    }
    for key in (
        "invoicing",
        "returnUrl",
        "serviceLabel",
        "description",
        "checkoutDisplay",
        "checkoutPreferences",
        "merchantAccountId",
        "metadata",
    ):
        value = request.get(key)
        if value is not None:
            migrated[key] = value
    return migrated


def _money(
    value,
    name: str,
    currency: str,
    *,
    decimal_places: int = 2,
) -> dict:
    if not isinstance(value, dict):
        raise _error(
            "checkout_payment_projection_invalid",
            f"The Payment is missing {name}",
            "Retrieve the authoritative Payment again before updating Odoo.",
        )
    raw = value.get("value")
    if value.get("currency") != currency or not isinstance(raw, str) or not MONEY_PATTERN.fullmatch(raw):
        raise _error(
            "checkout_payment_projection_invalid",
            f"The Payment returned an invalid {name}",
            "Keep the check locked and reconcile the Payment in Timbro.",
        )
    fraction = raw.partition(".")[2]
    if len(fraction) > decimal_places:
        raise _error(
            "checkout_payment_projection_invalid",
            f"The Payment returned an invalid {name}",
            "Keep the check locked and reconcile the Payment in Timbro.",
        )
    minor_units = int((Decimal(raw) * (Decimal(10) ** decimal_places)).quantize(Decimal("1")))
    return {"currency": currency, "minorUnits": minor_units}


def _fiscal_recipient_buyer(value, document_type: str) -> dict | None:
    if value is None:
        if document_type == "consumer":
            return None
        raise _error(
            "checkout_fiscal_recipient_invalid",
            "The selected fiscal document requires an identified buyer",
            "Keep the check locked and retrieve the payer's fiscal selection again.",
        )
    if not isinstance(value, dict):
        raise _error(
            "checkout_fiscal_recipient_invalid",
            "Checkout returned an invalid fiscal buyer",
            "Keep the check locked and retrieve the payer's fiscal selection again.",
        )
    identity_kind = value.get("identityKind")
    legal_name = _bounded_text(value.get("legalName"), "fiscal buyer legal name", 256)
    if identity_kind == "domestic":
        tax_id = re.sub(r"[- ]", "", str(value.get("taxId") or ""))
        if not re.fullmatch(r"[0-9]{9}|[0-9]{11}", tax_id):
            raise _error(
                "checkout_fiscal_recipient_invalid",
                "Checkout returned an invalid domestic fiscal buyer",
                "Keep the check locked and retrieve the payer's fiscal selection again.",
            )
        if document_type == "government" and len(tax_id) != 9:
            raise _error(
                "checkout_fiscal_recipient_invalid",
                "A government fiscal buyer must have a nine-digit RNC",
                "Keep the check locked and reconcile the government buyer.",
            )
        return {
            "identityKind": "domestic",
            "taxId": tax_id,
            "foreignId": None,
            "legalName": legal_name,
        }
    if identity_kind == "foreign" and document_type == "consumer":
        foreign_id = _bounded_text(value.get("foreignId"), "foreign fiscal buyer ID", 20)
        if not FOREIGN_ID_PATTERN.fullmatch(foreign_id):
            raise _error(
                "checkout_fiscal_recipient_invalid",
                "Checkout returned an invalid foreign fiscal buyer ID",
                "Keep the check locked and reconcile the payer's fiscal selection.",
            )
        result = {
            "identityKind": "foreign",
            "taxId": None,
            "foreignId": foreign_id,
            "legalName": legal_name,
        }
        for key, name, maximum in (
            ("address", "fiscal buyer address", 100),
            ("contactName", "fiscal buyer contact name", 80),
            ("email", "fiscal buyer email", 80),
        ):
            if value.get(key):
                result[key] = _bounded_text(value[key], name, maximum)
        return result
    raise _error(
        "checkout_fiscal_recipient_invalid",
        "Checkout returned a fiscal buyer that is not valid for the selected document type",
        "Keep the check locked and reconcile the payer's fiscal selection.",
    )


def normalize_checkout_payment(
    payment: dict,
    *,
    expected_source: dict,
    expected_sale_sha256: str,
    expected_currency: str,
    expected_amount_minor_units: int,
    expected_decimal_places: int = 2,
) -> dict:
    """Validate an authoritative merchant Payment before applying it to Odoo."""
    if not isinstance(payment, dict) or payment.get("object") != "payment":
        raise _error(
            "checkout_payment_projection_invalid",
            "Checkout did not return a Payment resource",
            "Keep the check locked and retrieve the Payment again.",
        )
    payment_id = _bounded_text(payment.get("id"), "Payment ID", 128)
    status = payment.get("status")
    if status not in PAYMENT_STATUSES:
        raise _error(
            "checkout_payment_status_unknown",
            "Checkout returned an unknown Payment status",
            "Update the connector before applying this Payment to Odoo.",
        )
    if _source(payment.get("source")) != _source(expected_source):
        raise _error(
            "checkout_payment_source_conflict",
            "The Payment belongs to a different POS source snapshot",
            "Keep the check locked and reconcile the Payment identity.",
        )
    sale = payment.get("sale")
    if not isinstance(sale, dict) or canonical_sale_sha256(sale) != expected_sale_sha256:
        raise _error(
            "checkout_payment_sale_conflict",
            "The Payment sale does not match the reserved POS check",
            "Keep the check locked and reconcile the immutable sale snapshot.",
        )
    amount = _money(payment.get("amount"), "payment amount", expected_currency, decimal_places=expected_decimal_places)
    if amount["minorUnits"] != expected_amount_minor_units:
        raise _error(
            "checkout_payment_amount_conflict",
            "The Payment amount does not match the reserved POS check",
            "Keep the check locked and reconcile the Payment amount.",
        )
    voluntary_tip = _money(
        payment.get("voluntaryTip"),
        "voluntary tip",
        expected_currency,
        decimal_places=expected_decimal_places,
    )
    total_amount = _money(
        payment.get("totalAmount"),
        "total captured amount",
        expected_currency,
        decimal_places=expected_decimal_places,
    )
    if total_amount["minorUnits"] != amount["minorUnits"] + voluntary_tip["minorUnits"]:
        raise _error(
            "checkout_payment_total_conflict",
            "The Payment total does not equal the sale amount plus voluntary tip",
            "Keep the check locked and reconcile the Payment totals.",
        )
    checkout = payment.get("checkout")
    checkout_url = None
    checkout_url_expires_at = None
    if checkout is None:
        if status == "requires_customer_action":
            raise _error(
                "checkout_next_action_missing",
                "Checkout requires customer action but returned no next action",
                "Keep the check locked and retrieve the Payment again.",
            )
    else:
        if not isinstance(checkout, dict) or set(checkout) != {"url", "expiresAt"}:
            raise _error(
                "checkout_next_action_unknown",
                "Checkout returned an unsupported customer action",
                "Update the connector before using this Checkout action.",
            )
        checkout_url = _bounded_text(checkout.get("url"), "Checkout payer URL", 2048)
        if not is_explicit_public_https_url(checkout_url):
            raise _error(
                "checkout_url_invalid",
                "Checkout returned a non-public HTTPS payer URL",
                "Keep the check locked and inspect the configured Checkout origin.",
            )
        checkout_url_expires_at = _bounded_text(checkout.get("expiresAt"), "Checkout payer URL expiry", 64)
        if not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}[Tt]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[Zz]|[+-]\d{2}:\d{2})",
            checkout_url_expires_at,
        ):
            raise _error(
                "checkout_url_expiry_invalid",
                "Checkout returned an invalid payer URL expiry",
                "Keep the check locked and retrieve the Payment again.",
            )
        parsed_expiry = checkout_url_expires_at
        if parsed_expiry.endswith(("Z", "z")):
            parsed_expiry = parsed_expiry[:-1] + "+00:00"
        try:
            expiry = datetime.fromisoformat(parsed_expiry)
        except ValueError as exc:
            raise _error(
                "checkout_url_expiry_invalid",
                "Checkout returned an invalid payer URL expiry",
                "Keep the check locked and retrieve the Payment again.",
            ) from exc
        if expiry.tzinfo is None or expiry.utcoffset() is None:
            raise _error(
                "checkout_url_expiry_invalid",
                "Checkout returned a payer URL expiry without a timezone",
                "Keep the check locked and retrieve the Payment again.",
            )

    allocations = []
    captured = payment.get("capturedPayment")
    if status == "succeeded":
        raw_allocations = captured.get("allocations") if isinstance(captured, dict) else None
        if not isinstance(raw_allocations, list) or not raw_allocations:
            raise _error(
                "checkout_allocations_missing",
                "A succeeded Payment has no captured allocations",
                "Keep the check locked and retrieve the Payment again.",
            )
        seen = set()
        for raw in raw_allocations:
            allocation_id = _bounded_text(raw.get("id"), "captured allocation ID", 128)
            if allocation_id in seen:
                raise _error(
                    "checkout_allocation_duplicate",
                    "Checkout returned the same captured allocation more than once",
                    "Keep the check locked and reconcile the Payment in Timbro.",
                )
            seen.add(allocation_id)
            allocation_amount = _money(
                raw.get("amount"),
                "captured allocation amount",
                expected_currency,
                decimal_places=expected_decimal_places,
            )
            if allocation_amount["minorUnits"] <= 0:
                raise _error(
                    "checkout_allocation_invalid",
                    "A captured allocation must be greater than zero",
                    "Keep the check locked and reconcile the Payment in Timbro.",
                )
            payment_method_summary = raw.get("paymentMethodSummary")
            allocations.append(
                {
                    "id": allocation_id,
                    "amount": allocation_amount,
                    "paymentMethodSummary": payment_method_summary,
                    "dgiiPaymentMethod": dgii_payment_method_for_summary(payment_method_summary),
                }
            )
        if sum(item["amount"]["minorUnits"] for item in allocations) != total_amount["minorUnits"]:
            raise _error(
                "checkout_allocation_total_conflict",
                "Captured allocations do not equal the Payment total",
                "Keep the check locked and reconcile the Payment in Timbro.",
            )

    fiscal_document = payment.get("fiscalDocument")
    fiscal_recipient = None
    if status == "succeeded":
        if not isinstance(fiscal_document, dict) or fiscal_document.get("issuanceMode") != "externally_coordinated":
            raise _error(
                "checkout_fiscal_recipient_missing",
                "The succeeded Payment has no externally coordinated fiscal selection",
                "Keep the check locked and reconcile the payer's fiscal selection.",
            )
        kind = fiscal_document.get("kind")
        if kind not in CHECKOUT_TYPES:
            raise _error(
                "checkout_fiscal_recipient_invalid",
                "Checkout returned an unsupported fiscal document type",
                "Keep the check locked and inspect the payer's fiscal selection.",
            )
        fiscal_recipient = {
            "revision": fiscal_document.get("revision"),
            "type": kind,
            "buyer": _fiscal_recipient_buyer(fiscal_document.get("buyer"), kind),
            "governmentEligibility": fiscal_document.get("governmentEligibility"),
            "delivery": fiscal_document.get("delivery"),
            "status": fiscal_document.get("status"),
        }
        if not isinstance(fiscal_recipient["revision"], int) or fiscal_recipient["revision"] < 1:
            raise _error(
                "checkout_fiscal_recipient_invalid",
                "Checkout returned an invalid fiscal selection revision",
                "Keep the check locked and retrieve the Payment again.",
            )

    return {
        "id": payment_id,
        "status": status,
        "checkoutUrl": checkout_url,
        "checkoutUrlExpiresAt": checkout_url_expires_at,
        "amount": amount,
        "voluntaryTip": voluntary_tip,
        "totalAmount": total_amount,
        "allocations": allocations,
        "fiscalRecipient": fiscal_recipient,
        "releaseConfirmed": status in {"canceled", "expired"},
    }
