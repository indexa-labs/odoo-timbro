# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import re
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite, ulp

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError
from odoo.tools import html2plaintext

from odoo.addons.l10n_do_timbro.models.mapping import (
    MappingError,
    check_fiscal_totals,
    reconcile_source_net_unit_price,
)

from .checkout_mapping import dgii_payment_method_for_summary
from .payment_projection import (
    PaymentProjectionError,
    reconciled_fiscal_payment_allocations,
)
from .pos_config import CONSUMER_IDENTITY_THRESHOLD_DOP, ORDINARY_DOCUMENT_CODES


CHECKOUT_QUANTITY_QUANTUM = Decimal("0.01")
CHECKOUT_UNIT_PRICE_QUANTUM = Decimal("0.0001")
CHECKOUT_MONEY_QUANTUM = Decimal("0.01")
CHECKOUT_TAX_RATES = {
    "itbis_18": Decimal("18"),
    "itbis_16": Decimal("16"),
    "zero_rated": Decimal("0"),
    "exempt": Decimal("0"),
    "non_billable": Decimal("0"),
}
GOVERNMENT_ENTITY_KINDS = frozenset({
    "central_government",
    "decentralized_or_autonomous",
    "social_security",
    "other_noncommercial_government",
})
SPECIAL_REGIME_BASIS_KINDS = frozenset({"special_law", "ratified_contract", "ratified_agreement"})
EXPORTER_KINDS = frozenset({"national_exporter", "free_zone_business"})
ELIGIBILITY_FIELDS = {
    "44": ("timbro_special_regime_basis_kind", "timbro_special_regime_authority_reference"),
    "45": ("timbro_government_entity_kind", "timbro_government_authority_reference"),
    "46": ("timbro_exporter_kind", "timbro_export_authority_reference"),
}
REQUIRED_LINE_TREATMENTS = {"44": "exempt", "46": "zero_rated"}
DOMESTIC_TAX_ID_RE = re.compile(r"[0-9]{9}(?:[0-9]{2})?")
FOREIGN_IDENTIFIER_MAX_LENGTH = 20


def _decimal_text(value, quantum=CHECKOUT_MONEY_QUANTUM):
    return format(Decimal(str(value)).quantize(quantum, rounding=ROUND_HALF_UP), "f")


def _checkout_decimal_text(value, quantum, precision_error):
    number = Decimal(str(value))
    rounded = number.quantize(quantum, rounding=ROUND_HALF_UP)
    if number != rounded:
        floating_value = float(number)
        floating_noise = (
            Decimal(str(ulp(floating_value))) * 4
            if isfinite(floating_value)
            else Decimal("0")
        )
        if abs(number - rounded) > floating_noise:
            raise UserError(precision_error)
    return format(rounded, "f")


def _document_code_for_partner(partner):
    return "31" if partner._timbro_has_domestic_tax_id() else "32"


def _is_explicit_reference(value):
    return isinstance(value, str) and bool(value.strip())


def _has_foreign_identifier(partner):
    return (
        partner._timbro_is_foreign_buyer()
        and bool(partner.vat)
        and len(partner.vat) <= FOREIGN_IDENTIFIER_MAX_LENGTH
    )


def _special_regime_issue(partner, basis_kind, authority_reference):
    buyer_kind = partner.commercial_partner_id.timbro_e44_buyer_kind
    if not buyer_kind:
        return _("El tipo E44 requiere un cliente marcado como comprador de regímenes especiales.")
    if buyer_kind == "domestic" and not (
        partner._timbro_has_domestic_tax_id()
        and DOMESTIC_TAX_ID_RE.fullmatch(_normalized_domestic_tax_id(partner.vat))
    ):
        return _("El tipo E44 para un contribuyente dominicano requiere su RNC o cédula.")
    if buyer_kind == "foreign_diplomat" and not _has_foreign_identifier(partner):
        return _("El tipo E44 para un diplomático requiere un cliente con identidad extranjera y su identificación.")
    if basis_kind not in SPECIAL_REGIME_BASIS_KINDS or not _is_explicit_reference(authority_reference):
        return _("El tipo E44 requiere una base legal y referencia de autoridad explícitas.")
    return False


def _export_issue(partner, exporter_kind, authority_reference):
    if not _has_foreign_identifier(partner):
        return _("El tipo E46 requiere un cliente del exterior con su identificación.")
    if exporter_kind not in EXPORTER_KINDS or not _is_explicit_reference(authority_reference):
        return _("El tipo E46 requiere la clasificación de exportador y la referencia de autoridad.")
    return False


def _line_taxes_fit(taxes, code):
    base_taxes = taxes.filtered("timbro_tax_treatment")
    additional_taxes = taxes - base_taxes
    if base_taxes.mapped("timbro_tax_treatment") != [REQUIRED_LINE_TREATMENTS[code]]:
        return False
    if code == "44":
        return all(
            tax.timbro_special_regime_additional_code and tax.timbro_additional_tax == "none"
            for tax in additional_taxes
        )
    return not additional_taxes


def _line_tax_issue(code):
    if code == "44":
        return _("El tipo E44 requiere un impuesto exento en todas las líneas.")
    return _("El tipo E46 requiere ITBIS tasa cero en todas las líneas, sin impuestos adicionales.")


def _compact_text(value):
    return " ".join(str(value or "").split())


def _normalized_domestic_tax_id(value):
    return re.sub(r"[- ]", "", str(value or ""))


def _domestic_tax_id_variants(value):
    normalized = _normalized_domestic_tax_id(value)
    variants = {normalized}
    if len(normalized) == 9:
        variants.add(f"{normalized[0]}-{normalized[1:3]}-{normalized[3:8]}-{normalized[8]}")
    elif len(normalized) == 11:
        variants.add(f"{normalized[:3]}-{normalized[3:10]}-{normalized[10]}")
    return tuple(variants)


class PosOrder(models.Model):
    _inherit = "pos.order"

    @api.model
    def _load_pos_data_read(self, records, config):
        # `pos.order` intentionally leaves `_load_pos_data_fields` empty in
        # Community, which makes the generic loader retain the complete
        # native order shape. Turning that empty list into a connector-only
        # field list drops fields such as `state` and breaks consumers including
        # pos_self_order. Preserve the upstream projection and add only our
        # fields to each returned record.
        result = super()._load_pos_data_read(records, config)
        if not result:
            return result
        extra_fields = (
            "checkout_attempt_id", "checkout_attempt_state", "checkout_payment_status",
            "checkout_payment_id", "checkout_url", "checkout_locked", "checkout_message",
        )
        extra_by_id = {
            values["id"]: values
            for values in records.read(list(extra_fields), load=False)
        }
        for values in result:
            values.update(extra_by_id.get(values["id"], {}))
        return result

    timbro_document_code = fields.Selection(
        selection=[
            ("31", "Factura de Crédito Fiscal (E31)"),
            ("32", "Factura de Consumo (E32)"),
            ("44", "Comprobante para Regímenes Especiales (E44)"),
            ("45", "Factura Gubernamental (E45)"),
            ("46", "Factura de Exportación (E46)"),
        ],
        string="Tipo de comprobante Timbro",
        copy=False,
        readonly=True,
    )
    timbro_government_entity_kind = fields.Selection(
        selection=[
            ("central_government", "Gobierno central"),
            ("decentralized_or_autonomous", "Descentralizada o autónoma"),
            ("social_security", "Seguridad social"),
            ("other_noncommercial_government", "Otra entidad gubernamental no comercial"),
        ],
        string="Entidad gubernamental Timbro",
        copy=False,
        readonly=True,
    )
    timbro_government_authority_reference = fields.Char(
        string="Referencia de autoridad gubernamental Timbro",
        copy=False,
        readonly=True,
    )
    timbro_special_regime_basis_kind = fields.Selection(
        selection=[
            ("special_law", "Ley especial"),
            ("ratified_contract", "Contrato ratificado"),
            ("ratified_agreement", "Acuerdo ratificado"),
        ],
        string="Base legal E44 Timbro",
        copy=False,
        readonly=True,
    )
    timbro_special_regime_authority_reference = fields.Char(
        string="Referencia de autoridad E44 Timbro",
        copy=False,
        readonly=True,
    )
    timbro_exporter_kind = fields.Selection(
        selection=[
            ("national_exporter", "Exportador nacional"),
            ("free_zone_business", "Empresa de zona franca"),
        ],
        string="Clasificación de exportador E46 Timbro",
        copy=False,
        readonly=True,
    )
    timbro_export_authority_reference = fields.Char(
        string="Referencia de autoridad E46 Timbro",
        copy=False,
        readonly=True,
    )
    timbro_fiscal_state = fields.Selection(
        selection=[
            ("commercial_paid", "Pagado comercialmente"),
            ("fiscal_pending", "Factura en proceso"),
            ("fiscal_issued", "Factura emitida"),
            ("fiscal_unknown", "Factura sin confirmar"),
            ("action_required", "Factura con problema"),
        ],
        string="Estado fiscal Timbro",
        compute="_compute_timbro_fiscal_state",
        store=True,
        readonly=True,
    )
    checkout_attempt_ids = fields.One2many(
        "pos_timbro.checkout_attempt", "order_id", string="Intentos Checkout", readonly=True, copy=False,
    )
    checkout_attempt_id = fields.Many2one(
        "pos_timbro.checkout_attempt", compute="_compute_checkout_projection", store=True,
        string="Intento Checkout", readonly=True, copy=False,
    )
    checkout_attempt_state = fields.Selection(
        related="checkout_attempt_id.state", string="Estado del intento Checkout",
        store=True, readonly=True, copy=False,
    )
    checkout_payment_status = fields.Char(
        related="checkout_attempt_id.payment_status", string="Estado del pago Checkout",
        store=True, readonly=True, copy=False,
    )
    checkout_payment_id = fields.Char(
        related="checkout_attempt_id.payment_id", string="ID del pago Checkout",
        store=True, readonly=True, copy=False,
    )
    checkout_url = fields.Char(
        related="checkout_attempt_id.checkout_url", string="Enlace de Checkout",
        store=True, readonly=True, copy=False,
    )
    checkout_locked = fields.Boolean(
        related="checkout_attempt_id.locked", string="Cuenta bloqueada por Checkout",
        store=True, readonly=True, copy=False,
    )
    checkout_message = fields.Text(
        related="checkout_attempt_id.last_error_message", string="Mensaje de Checkout",
        store=True, readonly=True, copy=False,
    )
    checkout_refund_ids = fields.One2many(
        "pos_timbro.checkout_refund", "order_id", string="Devoluciones Checkout", readonly=True, copy=False,
    )
    checkout_native_refund_ids = fields.One2many(
        "pos_timbro.checkout_refund", "refund_order_id",
        string="Coordinaciones de esta devolución", readonly=True, copy=False,
    )
    checkout_refund_id = fields.Many2one(
        "pos_timbro.checkout_refund", compute="_compute_checkout_refund_projection",
        store=True, string="Última devolución Checkout", readonly=True, copy=False,
    )
    checkout_refund_state = fields.Selection(
        related="checkout_refund_id.state", store=True,
        string="Estado de devolución Checkout", readonly=True, copy=False,
    )

    @api.depends(
        "state", "config_id.timbro_enabled", "account_move",
        "account_move.timbro_operation_status",
    )
    def _compute_timbro_fiscal_state(self):
        for order in self:
            if order.state not in ("paid", "done"):
                order.timbro_fiscal_state = False
            elif not order.config_id.timbro_enabled:
                order.timbro_fiscal_state = "commercial_paid"
            elif not order.account_move:
                order.timbro_fiscal_state = "fiscal_pending"
            elif order.account_move.timbro_operation_status in {"accepted", "accepted_with_findings"}:
                order.timbro_fiscal_state = "fiscal_issued"
            elif order.account_move.timbro_operation_status == "outcome_unknown":
                order.timbro_fiscal_state = "fiscal_unknown"
            elif order.account_move.timbro_operation_status in {
                "rejected", "authority_rejected", "intervention_required", "blocked"
            }:
                order.timbro_fiscal_state = "action_required"
            else:
                order.timbro_fiscal_state = "fiscal_pending"

    @api.depends("checkout_attempt_ids", "checkout_attempt_ids.state", "checkout_attempt_ids.payment_id", "checkout_attempt_ids.locked")
    def _compute_checkout_projection(self):
        for order in self:
            order.checkout_attempt_id = order.checkout_attempt_ids.sorted(key=lambda attempt: attempt.id, reverse=True)[:1]

    @api.depends(
        "checkout_refund_ids", "checkout_refund_ids.state", "checkout_refund_ids.refund_id",
        "checkout_native_refund_ids", "checkout_native_refund_ids.state",
        "checkout_native_refund_ids.refund_id",
    )
    def _compute_checkout_refund_projection(self):
        for order in self:
            rows = order.checkout_refund_ids | order.checkout_native_refund_ids
            order.checkout_refund_id = rows.sorted(key=lambda refund: refund.id, reverse=True)[:1]

    def _timbro_checkout_active_attempt(self):
        self.ensure_one()
        return self.env["pos_timbro.checkout_attempt"].search([
            ("order_id", "=", self.id),
            "|", ("state", "in", ("reserved", "creating", "collecting", "reconciling", "releasing")),
            ("locked", "=", True),
        ], limit=1)

    def _timbro_checkout_lock_order(self):
        self.ensure_one()
        self.env.cr.execute("SELECT id FROM pos_order WHERE id = %s FOR UPDATE", [self.id])
        self.invalidate_recordset()

    def _timbro_checkout_line_snapshot(self, line):
        if line.qty <= 0:
            raise UserError(_("Checkout solo admite cantidades positivas en una venta."))
        if line.discount < 0 or line.discount > 100:
            raise UserError(_("El descuento de una línea Checkout debe estar entre 0 % y 100 %."))

        taxes = line.tax_ids_after_fiscal_position
        additional_taxes = taxes.filtered(
            lambda tax: tax.timbro_additional_tax != "none"
            or tax.timbro_special_regime_additional_code
        )
        if any(tax.timbro_special_regime_additional_code for tax in additional_taxes):
            raise UserError(_(
                "Checkout no representa impuestos adicionales E44. Use otro medio de cobro para esta venta."
            ))
        legal_taxes = additional_taxes.filtered(
            lambda tax: tax.timbro_additional_tax == "legal_tip"
        )
        if len(legal_taxes) > 1 or len(additional_taxes) != len(legal_taxes):
            raise UserError(_(
                "Checkout solo admite un impuesto adicional de propina legal por línea."
            ))
        base_taxes = taxes - additional_taxes
        if len(base_taxes) != 1 or not base_taxes.timbro_tax_treatment:
            raise UserError(_(
                "Cada línea necesita exactamente una clasificación fiscal Timbro después de la posición fiscal."
            ))
        base_tax = base_taxes[0]
        treatment = base_tax.timbro_tax_treatment
        expected_rate = CHECKOUT_TAX_RATES.get(treatment)
        if (
            expected_rate is None
            or base_tax.amount_type != "percent"
            or Decimal(str(base_tax.amount)) != expected_rate
            or base_tax.include_base_amount
        ):
            raise UserError(_(
                "La tasa configurada no coincide con la clasificación fiscal %(treatment)s de Checkout.",
                treatment=treatment,
            ))
        legal_tip = bool(legal_taxes)
        if legal_tip:
            legal_tax = legal_taxes[0]
            if treatment == "non_billable":
                raise UserError(_("Una línea no facturable no puede llevar propina legal."))
            if (
                legal_tax.amount_type != "percent"
                or Decimal(str(legal_tax.amount)) != Decimal("10")
                or legal_tax.price_include
                or legal_tax.include_base_amount
            ):
                raise UserError(_(
                    "La propina legal de Checkout debe ser un impuesto de venta de 10 %, no incluido en el precio."
                ))

        discounted_unit = Decimal(str(line.price_unit)) * (
            Decimal("1") - Decimal(str(line.discount or 0)) / Decimal("100")
        )
        if discounted_unit < 0:
            raise UserError(_("Checkout no admite un precio unitario negativo."))
        computed = taxes.compute_all(
            float(discounted_unit),
            currency=self.currency_id,
            quantity=line.qty,
            product=line.product_id,
            partner=self.partner_id,
        )
        tax_results = computed.get("taxes") or []
        known_tax_ids = set(base_taxes.ids + legal_taxes.ids)
        if any(result.get("id") not in known_tax_ids for result in tax_results):
            raise UserError(_(
                "La línea contiene un impuesto que Checkout no puede representar."
            ))
        base_tax_amount = sum(
            (Decimal(str(result["amount"])) for result in tax_results if result.get("id") in base_taxes.ids),
            Decimal("0"),
        )
        legal_tip_amount = sum(
            (Decimal(str(result["amount"])) for result in tax_results if result.get("id") in legal_taxes.ids),
            Decimal("0"),
        )
        total_excluded = Decimal(str(computed["total_excluded"]))
        total_included = Decimal(str(computed["total_included"]))
        if treatment == "non_billable" and not self.currency_id.is_zero(float(base_tax_amount)):
            raise UserError(_("Una línea no facturable de Checkout no puede tener impuesto."))

        template = line.product_id.product_tmpl_id
        public_description = _compact_text(html2plaintext(template.public_description or ""))
        product = {
            "id": f"odoo-product:{line.product_id.id}",
            "sku": line.product_id.default_code,
            "name": line.product_id.display_name,
            "description": public_description or None,
            "image_url": template.timbro_checkout_image_url,
        }
        item = {
            "id": f"odoo-pos-line:{line.uuid or line.id}",
            "description": line.full_product_name or line.product_id.display_name,
            "quantity": _checkout_decimal_text(
                line.qty,
                CHECKOUT_QUANTITY_QUANTUM,
                _(
                    "La cantidad de la línea tiene más de 2 decimales y Checkout "
                    "no puede representarla sin cambiar la venta."
                ),
            ).rstrip("0").rstrip("."),
            "unit": "unit",
            "unit_price": _checkout_decimal_text(
                discounted_unit,
                CHECKOUT_UNIT_PRICE_QUANTUM,
                _(
                    "El precio unitario de la línea tiene más de 4 decimales y Checkout "
                    "no puede representarlo sin cambiar la venta."
                ),
            ),
            "item_kind": "service" if line.product_id.type == "service" else "good",
            "tax_kind": treatment,
            "tax_included": bool(base_tax.price_include),
            "legal_tip": legal_tip,
            "product": product,
        }
        gross_unit_price = None
        if treatment in ("itbis_18", "itbis_16") and base_tax.price_include:
            base_computed = base_taxes.compute_all(
                float(discounted_unit),
                currency=self.currency_id,
                quantity=line.qty,
                product=line.product_id,
                partner=self.partner_id,
            )
            try:
                gross_unit_price = reconcile_source_net_unit_price(
                    base_computed["total_included"], line.qty, self.currency_id.rounding
                )
            except MappingError:
                pass
        fiscal_line = {
            "source_line_id": line.id,
            "description": item["description"][:80],
            "quantity": line.qty,
            "unit_price": reconcile_source_net_unit_price(total_excluded, line.qty, self.currency_id.rounding),
            "gross_unit_price": gross_unit_price,
            "tax_treatment": treatment,
            "additional_tax": "legal_tip" if legal_tip else None,
        }
        return item, fiscal_line, {
            "net": Decimal("0") if treatment == "non_billable" else total_excluded,
            "tax": Decimal("0") if treatment == "non_billable" else base_tax_amount,
            "legal_tip": Decimal("0") if treatment == "non_billable" else legal_tip_amount,
            "legal_tip_base": total_excluded if legal_tip else Decimal("0"),
            "non_billable": total_included if treatment == "non_billable" else Decimal("0"),
            "payable": total_included,
        }

    def _timbro_checkout_snapshot(self, source_version):
        """Build the immutable payable sale before any Checkout network call."""
        self.ensure_one()
        if not self.config_id.checkout_enabled:
            raise UserError(_("Checkout Timbro no está activado para esta configuración POS."))
        if not self.lines:
            raise UserError(_("Agregue al menos un producto antes de abrir Checkout."))
        items = []
        fiscal_lines = []
        totals = {
            "net": Decimal("0"),
            "tax": Decimal("0"),
            "legal_tip": Decimal("0"),
            "legal_tip_base": Decimal("0"),
            "non_billable": Decimal("0"),
            "payable": Decimal("0"),
        }
        for line in self.lines.filtered(lambda candidate: not getattr(candidate, "timbro_checkout_tip", False)):
            item, fiscal_line, amounts = self._timbro_checkout_line_snapshot(line)
            items.append(item)
            fiscal_lines.append(fiscal_line)
            for key in totals:
                totals[key] += amounts[key]
        if not items:
            raise UserError(_("El pedido no tiene líneas cobrables para Checkout."))
        currency_quantum = Decimal(1).scaleb(-self.currency_id.decimal_places)
        gateway_legal_tip = (totals["legal_tip_base"] * Decimal("0.10")).quantize(
            currency_quantum,
            rounding=ROUND_HALF_UP,
        )
        if totals["legal_tip"].quantize(currency_quantum, rounding=ROUND_HALF_UP) != gateway_legal_tip:
            raise UserError(_(
                "El redondeo de la propina legal de esta cuenta no se puede representar en Checkout. "
                "Use otro medio de cobro."
            ))
        if not self.currency_id.is_zero(float(totals["payable"] - Decimal(str(self.amount_total)))):
            raise UserError(_(
                "El detalle fiscal de Checkout no coincide con el total calculado por Odoo. Revise impuestos y redondeo."
            ))
        document_type = self.timbro_document_code or _document_code_for_partner(self.partner_id)
        try:
            check_fiscal_totals({
                "document_type": document_type,
                "amount_tax": self.amount_tax,
                "amount_total": totals["payable"] - totals["non_billable"],
                "lines": fiscal_lines,
            })
        except MappingError as error:
            raise UserError(_("%(problem)s. %(action)s", problem=error, action=error.action)) from error
        installation_id = self.company_id._timbro_installation_identity()
        source = {
            "id": f"odoo:{installation_id}:company:{self.company_id.id}:pos.order:{self.uuid or self.id}",
            "version": source_version,
        }
        buyer = {"kind": "anonymous"}
        if self.partner_id and self.partner_id.vat:
            identity_kind = self.partner_id.timbro_fiscal_identity_kind or "automatic"
            is_foreign = identity_kind == "foreign" or (
                identity_kind == "automatic"
                and self.partner_id.country_id.code not in (False, "DO")
            )
            buyer = {
                "kind": "identified",
                "identity_kind": "foreign" if is_foreign else "domestic",
                "tax_id": self.partner_id.vat,
                "foreign_id": self.partner_id.vat,
                "legal_name": self.partner_id.name,
                "email": self.partner_id.email,
                "address": self.partner_id.contact_address,
            }
        return {
            "source": source,
            "reference": self.pos_reference or self.name or f"POS-{self.id}",
            "currency": self.currency_id.name,
            "items": items,
            "totals": {
                "net": _decimal_text(totals["net"]),
                "tax": _decimal_text(totals["tax"]),
                "legal_tip": _decimal_text(totals["legal_tip"]),
                "non_billable": _decimal_text(totals["non_billable"]),
                "total": _decimal_text(totals["payable"]),
            },
            "document_type": document_type,
            "buyer": buyer,
            "government_entity_kind": self.timbro_government_entity_kind,
            "government_authority_reference": self.timbro_government_authority_reference,
            "service_label": self.config_id.name[:24],
            "table_identity": getattr(self, "table_id", False) and getattr(self.table_id, "id", False),
            "split_identity": getattr(self, "uuid", False),
        }

    def _timbro_checkout_partner_for_recipient(self, fiscal):
        self.ensure_one()
        buyer = fiscal.get("buyer")
        if fiscal.get("type") == "consumer" and not buyer:
            return self.config_id.timbro_anonymous_partner_id
        if not isinstance(buyer, dict):
            raise UserError(_("Checkout no devolvió el comprador requerido por el tipo fiscal."))

        identity_kind = buyer.get("identityKind")
        if identity_kind == "domestic":
            identifier = _normalized_domestic_tax_id(buyer.get("taxId"))
            variants = _domestic_tax_id_variants(identifier)
        elif identity_kind == "foreign":
            identifier = str(buyer.get("foreignId") or "").strip()
            variants = (identifier,)
        else:
            raise UserError(_("Checkout devolvió una identidad fiscal no admitida."))
        Partner = self.env["res.partner"]
        candidates = Partner.search([
            ("vat", "in", variants),
            "|", ("company_id", "=", False), ("company_id", "=", self.company_id.id),
        ])
        partner = candidates.filtered(
            lambda candidate: (
                _normalized_domestic_tax_id(candidate.vat) == identifier
                if identity_kind == "domestic"
                else str(candidate.vat or "").strip() == identifier
            )
        ).sorted(key=lambda candidate: (candidate.company_id != self.company_id, candidate.id))[:1]
        if partner:
            return partner

        values = {
            "name": buyer.get("legalName"),
            "vat": identifier,
            "company_id": self.company_id.id,
            "email": buyer.get("email"),
            "street": buyer.get("address"),
            "timbro_fiscal_identity_kind": identity_kind,
        }
        if identity_kind == "domestic":
            values["country_id"] = self.env.ref("base.do").id
        return Partner.create(values)

    def action_timbro_checkout_reserve(self):
        self.ensure_one()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(self)
        return attempt._safe_projection()

    def action_timbro_checkout_process(self):
        self.ensure_one()
        attempt = self._timbro_checkout_active_attempt() or self.checkout_attempt_id
        if not attempt:
            raise UserError(_(
                "Reserve esta cuenta para Checkout antes de procesar el pago."
            ))
        return attempt.action_process()

    def action_timbro_checkout_cancel(self):
        self.ensure_one()
        attempt = self._timbro_checkout_active_attempt() or self.checkout_attempt_id
        if not attempt:
            raise UserError(_("Este pedido no tiene un intento Checkout activo."))
        return attempt.action_cancel()

    def action_timbro_checkout_refund_reserve(self, reference=None):
        """Reserve the exact native POS refund order for Gateway recovery."""
        self.ensure_one()
        if not self.is_refund or not self.refunded_order_id:
            raise UserError(_("Abra la devolución desde una orden POS nativa enlazada a la venta original."))
        attempt = self.refunded_order_id.checkout_attempt_id
        if not attempt or attempt.state != "succeeded":
            raise UserError(_("Este pedido no tiene un Payment Checkout capturado y conciliado."))
        refund = self.env["pos_timbro.checkout_refund"]._create_for_attempt(
            attempt, self, reference=reference,
        )
        return refund._safe_projection()

    def action_timbro_checkout_refund_process(self):
        self.ensure_one()
        refund = self.checkout_refund_id
        if not refund and self.is_refund:
            refund = self.refunded_order_id.checkout_refund_ids.filtered(
                lambda row: row.refund_order_id == self
            )[:1]
        if not refund:
            raise UserError(_("Este pedido no tiene una devolución Checkout reservada."))
        return refund.action_process()

    def action_timbro_checkout_refund_attach_fiscal(self):
        self.ensure_one()
        refund = self.checkout_refund_id
        if not refund and self.is_refund:
            refund = self.refunded_order_id.checkout_refund_ids.filtered(
                lambda row: row.refund_order_id == self
            )[:1]
        if not refund:
            raise UserError(_("Este pedido no tiene una devolución Checkout."))
        return refund.action_attach_fiscal_coordination()

    def _timbro_checkout_apply_projection(self, attempt, normalized):
        self.ensure_one()
        fiscal = normalized.get("fiscalRecipient") or {}
        document_type = {"fiscal_credit": "31", "consumer": "32", "government": "45"}.get(fiscal.get("type"))
        if not document_type:
            raise UserError(_("Checkout devolvió un destinatario fiscal no admitido."))
        self._timbro_checkout_lock_order()
        if self.account_move:
            return
        partner = self._timbro_checkout_partner_for_recipient(fiscal)
        if not partner or (partner.company_id and partner.company_id != self.company_id):
            raise UserError(_("Checkout no devolvió un comprador fiscal válido para esta empresa."))
        self.with_context(timbro_checkout_internal=True).write({
            "partner_id": partner.id,
            "timbro_document_code": document_type,
            "timbro_government_entity_kind": (fiscal.get("governmentEligibility") or {}).get("entityKind") or self.timbro_government_entity_kind,
            "timbro_government_authority_reference": (fiscal.get("governmentEligibility") or {}).get("authorityReference") or self.timbro_government_authority_reference,
        })
        tip = normalized.get("voluntaryTip", {}).get("minorUnits", 0)
        tip_product = self.config_id._checkout_tip_product()
        if tip and (not tip_product or not tip_product.active):
            raise UserError(_("Checkout devolvió una propina pero no hay producto contable configurado."))
        if tip and not self.lines.filtered(lambda line: line.timbro_checkout_tip and line.timbro_checkout_tip_attempt_id == attempt.id):
            amount = tip / (10 ** self.currency_id.decimal_places)
            self.env["pos.order.line"].with_context(timbro_checkout_internal=True).create({
                "name": _("Propina voluntaria Checkout"),
                "full_product_name": _("Propina voluntaria Checkout"),
                "product_id": tip_product.id,
                "qty": 1,
                "price_unit": amount,
                "price_subtotal": amount,
                "price_subtotal_incl": amount,
                "order_id": self.id,
                "tax_ids": [(6, 0, [])],
                "timbro_checkout_tip": True,
                "timbro_checkout_tip_attempt_id": attempt.id,
            })
            self._compute_prices()
        method = self.config_id.checkout_payment_method_id
        for allocation in normalized.get("allocations", []):
            row = self.env["pos_timbro.checkout_allocation"].search([
                ("attempt_id", "=", attempt.id), ("allocation_id", "=", allocation["id"]),
            ], limit=1)
            if row and row.pos_payment_id:
                continue
            payment = self.env["pos.payment"].search([
                ("timbro_checkout_allocation_id", "=", allocation["id"]), ("company_id", "=", self.company_id.id),
            ], limit=1)
            if not payment:
                payment = self.env["pos.payment"].with_context(timbro_checkout_internal=True).create({
                    "name": f"Checkout {allocation['id']}",
                    "pos_order_id": self.id,
                    "amount": allocation["amount"]["minorUnits"] / (10 ** self.currency_id.decimal_places),
                    "payment_method_id": method.id,
                    "payment_ref_no": allocation["id"],
                    "payment_status": "succeeded",
                    "timbro_checkout_allocation_id": allocation["id"],
                })
            vals = {"attempt_id": attempt.id, "allocation_id": allocation["id"], "amount": allocation["amount"]["minorUnits"] / (10 ** self.currency_id.decimal_places), "payment_method_summary": allocation.get("paymentMethodSummary"), "pos_payment_id": payment.id}
            if not row:
                self.env["pos_timbro.checkout_allocation"].sudo().with_context(
                    timbro_checkout_internal=True,
                ).create(vals)
            else:
                row.with_context(timbro_checkout_internal=True).write({"pos_payment_id": payment.id})
        self._compute_prices()
        if not self._is_pos_order_paid():
            raise UserError(_("Las asignaciones capturadas no igualan el total del pedido POS."))
        if self.state == "draft":
            self.with_context(timbro_checkout_internal=True).action_pos_order_paid()
        if self.state == "paid" and self.to_invoice and not self.account_move:
            self.with_context(timbro_checkout_internal=True)._generate_pos_order_invoice()

    @api.model
    def _timbro_payment_values(self, order, session, config, *, refund_candidate=False):
        allowed_methods = session.payment_method_ids & config.payment_method_ids
        for command in order.get("payment_ids", []):
            if len(command) < 3 or command[0] not in (0, 1):
                continue
            payment_method_id = command[2].get("payment_method_id")
            payment_method = self.env["pos.payment.method"].browse(payment_method_id).exists()
            if not payment_method:
                raise ValidationError(_("El método de pago de la orden POS no existe."))
            if payment_method.company_id != config.company_id or payment_method not in allowed_methods:
                raise ValidationError(_(
                    "El método de pago no pertenece a la sesión y configuración POS autoritativas."
                ))
            if payment_method == config.checkout_payment_method_id:
                if not refund_candidate:
                    raise ValidationError(_(
                        "El método dedicado de Checkout solo puede aplicarse desde la conciliación del servidor."
                    ))

    @api.model
    def _timbro_authoritative_session(self, order):
        session = self.env["pos.session"].browse(order.get("session_id") or 0).exists()
        if not session:
            raise ValidationError(_("La sesión POS de la orden no existe."))
        client_config_id = order.get("config_id")
        if client_config_id and int(client_config_id) != session.config_id.id:
            raise ValidationError(_("La configuración POS enviada no coincide con la sesión POS."))
        client_company_id = order.get("company_id")
        if client_company_id and int(client_company_id) != session.company_id.id:
            raise ValidationError(_("La empresa enviada no coincide con la sesión POS."))
        return session, session.config_id

    @api.model
    def _timbro_prepare_order(self, order):
        session, config = self._timbro_authoritative_session(order)
        order["company_id"] = session.company_id.id
        if not config.timbro_enabled:
            return order
        refund_candidate = bool(order.get("is_refund")) or any(
            line[0] in (0, 1) and line[2].get("refunded_orderline_id")
            for line in order.get("lines", []) if len(line) > 2
        )
        self._timbro_payment_values(
            order, session, config, refund_candidate=refund_candidate,
        )
        if not config.timbro_anonymous_partner_id:
            raise ValidationError(_("Configure el consumidor final anónimo antes de usar este POS."))
        partner_id = order.get("partner_id") or config.timbro_anonymous_partner_id.id
        partner = self.env["res.partner"].browse(partner_id).exists()
        if not partner or (partner.company_id and partner.company_id != config.company_id):
            raise ValidationError(_("El comprador de la orden POS no pertenece a la empresa del POS."))
        if not order.get("partner_id"):
            order["partner_id"] = config.timbro_anonymous_partner_id.id
        if config.timbro_anonymous_partner_id.vat:
            raise ValidationError(_("El consumidor final anónimo no puede tener identificador fiscal."))
        if refund_candidate:
            if order.get("timbro_document_code"):
                raise ValidationError(_("Una devolución POS nativa no permite elegir un código fiscal ordinario."))
            self._timbro_clear_other_eligibility(order, None)
            order["to_invoice"] = True
            return order
        code = order.get("timbro_document_code") or _document_code_for_partner(partner)
        if code not in ORDINARY_DOCUMENT_CODES:
            raise ValidationError(_("El tipo de comprobante POS no está habilitado para este flujo."))
        self._timbro_clear_other_eligibility(order, code)
        if code in {"31", "45"} and not partner._timbro_has_domestic_tax_id():
            raise ValidationError(_("El tipo E%(code)s requiere seleccionar un cliente con RNC o cédula.", code=code))
        if code == "45" and (
            order.get("timbro_government_entity_kind") not in GOVERNMENT_ENTITY_KINDS
            or not isinstance(order.get("timbro_government_authority_reference"), str)
            or not order["timbro_government_authority_reference"].strip()
        ):
            raise ValidationError(_(
                "El tipo E45 requiere una clasificación gubernamental y referencia de autoridad explícitas antes de cobrar."
            ))
        issue = self._timbro_eligibility_issue(code, partner, order)
        if issue:
            raise ValidationError(issue)
        order["timbro_document_code"] = code
        order["to_invoice"] = True
        return order

    @api.model
    def _timbro_clear_other_eligibility(self, order, code):
        for field_code, field_names in ELIGIBILITY_FIELDS.items():
            if field_code != code:
                for field_name in field_names:
                    order[field_name] = False

    @api.model
    def _timbro_eligibility_issue(self, code, partner, values):
        if code == "44":
            return _special_regime_issue(
                partner,
                values.get("timbro_special_regime_basis_kind"),
                values.get("timbro_special_regime_authority_reference"),
            )
        if code == "46":
            return _export_issue(
                partner,
                values.get("timbro_exporter_kind"),
                values.get("timbro_export_authority_reference"),
            )
        return False

    def _timbro_line_tax_issue(self):
        self.ensure_one()
        code = self.timbro_document_code
        if code not in REQUIRED_LINE_TREATMENTS:
            return False
        if all(_line_taxes_fit(line.tax_ids_after_fiscal_position, code) for line in self.lines):
            return False
        return _line_tax_issue(code)

    def _timbro_validate_persisted_payment_methods(self):
        for order in self:
            session = order.session_id
            allowed_methods = session.payment_method_ids & order.config_id.payment_method_ids
            for payment in order.payment_ids:
                method = payment.payment_method_id
                if method.company_id != order.company_id or method not in allowed_methods:
                    raise ValidationError(_(
                        "El método de pago persistido no pertenece a la sesión y configuración POS autoritativas."
                    ))
                if method == order.config_id.checkout_payment_method_id:
                    if not order.is_refund and not payment.timbro_checkout_allocation_id:
                        raise ValidationError(_(
                            "El método dedicado de Checkout solo puede registrar asignaciones capturadas por el servidor."
                        ))

    def _timbro_validate_persisted_order(self):
        for order in self.filtered(lambda record: record.config_id.timbro_enabled):
            order._compute_prices()
            if not order._is_pos_order_paid():
                raise UserError(_("La orden POS no está totalmente pagada después de recalcular sus totales."))
            config = order.config_id
            partner = order.partner_id
            if not partner or (partner.company_id and partner.company_id != order.company_id):
                raise ValidationError(_("La orden POS no tiene un comprador válido para su empresa."))
            if not config.timbro_anonymous_partner_id or config.timbro_anonymous_partner_id.vat:
                raise ValidationError(_(
                    "El consumidor final anónimo debe existir y permanecer sin identificador fiscal."
                ))
            if order.is_refund:
                original = order.refunded_order_id
                if (
                    not original
                    or not original.account_move
                    or original.account_move.state != "posted"
                    or original.account_move.timbro_operation_status not in {"accepted", "accepted_with_findings"}
                ):
                    raise ValidationError(_(
                        "La devolución POS requiere una venta original con operación fiscal aceptada."
                    ))
                if order.amount_total >= 0 or not order.lines.filtered("refunded_orderline_id"):
                    raise ValidationError(_(
                        "La devolución POS debe tener líneas nativas enlazadas y un total negativo."
                    ))
                order._timbro_validate_persisted_payment_methods()
                checkout_method = order.config_id.checkout_payment_method_id
                checkout_payments = order.payment_ids.filtered(
                    lambda payment: not payment.is_change and payment.payment_method_id == checkout_method
                )
                if checkout_payments:
                    non_checkout = order.payment_ids.filtered(
                        lambda payment: not payment.is_change and payment.payment_method_id != checkout_method
                    )
                    if non_checkout:
                        raise ValidationError(_(
                            "Una devolución no puede mezclar Checkout con efectivo u otro terminal."
                        ))
                    attempt = original._timbro_checkout_succeeded_attempt()
                    if not attempt or checkout_method != attempt.config_id.checkout_payment_method_id:
                        raise ValidationError(_(
                            "El método Checkout solo puede devolver la venta vinculada a su Payment capturado."
                        ))
                continue
            if order.timbro_document_code not in ORDINARY_DOCUMENT_CODES:
                raise ValidationError(_("La orden POS no tiene un tipo de comprobante ordinario válido."))
            if order.timbro_document_code in {"31", "45"} and not partner._timbro_has_domestic_tax_id():
                raise ValidationError(_(
                    "El tipo E%(code)s requiere un comprador identificado.",
                    code=order.timbro_document_code,
                ))
            if order.timbro_document_code == "32" and not partner.vat and order._timbro_requires_consumer_identity():
                raise ValidationError(_(
                    "Para ventas de RD$250,000 o más, agrega el RNC o la cédula del cliente."
                ))
            if order.timbro_document_code == "45" and (
                order.timbro_government_entity_kind not in GOVERNMENT_ENTITY_KINDS
                or not isinstance(order.timbro_government_authority_reference, str)
                or not order.timbro_government_authority_reference.strip()
            ):
                raise ValidationError(_(
                    "El tipo E45 requiere una clasificación gubernamental y referencia de autoridad explícitas."
                ))
            issue = order._timbro_eligibility_issue(
                order.timbro_document_code,
                partner,
                {
                    field_name: order[field_name]
                    for field_names in ELIGIBILITY_FIELDS.values()
                    for field_name in field_names
                },
            ) or order._timbro_line_tax_issue()
            if issue:
                raise ValidationError(issue)
            order._timbro_validate_persisted_payment_methods()

    def _timbro_requires_consumer_identity(self):
        self.ensure_one()
        dop = self.env.ref("base.DOP")
        total_dop = self.currency_id._convert(
            self.amount_total, dop, self.company_id, fields.Date.to_date(self.date_order) or fields.Date.today(),
        )
        return dop.compare_amounts(total_dop, CONSUMER_IDENTITY_THRESHOLD_DOP) >= 0

    def write(self, vals):
        if not self.env.context.get("timbro_checkout_internal"):
            active = self.filtered(lambda record: record._timbro_checkout_active_attempt())
            fenced = {
                "lines", "payment_ids", "partner_id", "fiscal_position_id", "to_invoice",
                "timbro_document_code", "timbro_government_entity_kind", "timbro_government_authority_reference",
                "timbro_special_regime_basis_kind", "timbro_special_regime_authority_reference",
                "timbro_exporter_kind", "timbro_export_authority_reference",
                "session_id", "config_id", "table_id", "preset_id", "uuid", "state",
            }
            if active and fenced.intersection(vals):
                raise UserError(_("La orden está bloqueada mientras Checkout tiene una autorización activa."))
        fiscal_identity_fields = {
            "partner_id", "fiscal_position_id", "to_invoice", "timbro_document_code",
            "timbro_government_entity_kind", "timbro_government_authority_reference",
            "timbro_special_regime_basis_kind", "timbro_special_regime_authority_reference",
            "timbro_exporter_kind", "timbro_export_authority_reference",
        }
        requested = fiscal_identity_fields.intersection(vals)
        if requested:
            for order in self.filtered(lambda record: record.state != "draft"):
                current = order._convert_to_write({field: order[field] for field in requested})
                if any(current[field] != (vals[field] or False) for field in requested):
                    raise UserError(_("Los datos fiscales de una orden POS pagada no se pueden modificar."))
        return super().write(vals)

    def unlink(self):
        active = self.filtered(lambda record: record._timbro_checkout_active_attempt())
        if active:
            raise UserError(_("No se puede eliminar una orden mientras Checkout tiene una autorización activa."))
        return super().unlink()

    @api.model
    def _process_order(self, order, existing_order):
        order = self._timbro_prepare_order(order)
        return super()._process_order(order, existing_order)

    def process_saved_payments(self, order, existing_order):
        if existing_order.config_id.timbro_enabled and existing_order.account_move:
            currency = existing_order.currency_id
            if currency.compare_amounts(order.get("amount_total", 0.0), existing_order.amount_total) or (
                currency.compare_amounts(order.get("amount_paid", 0.0), existing_order.amount_paid)
            ):
                raise UserError(_("La factura de esta venta ya se emitió. Registra la propina en una venta nueva."))
            return
        super().process_saved_payments(order, existing_order)

    def action_pos_order_paid(self):
        self._timbro_validate_persisted_order()
        result = super().action_pos_order_paid()
        return result

    def _timbro_checkout_succeeded_attempt(self):
        self.ensure_one()
        attempts = self.env["pos_timbro.checkout_attempt"].search([
            ("order_id", "=", self.id),
            ("state", "=", "succeeded"),
            ("payment_status", "=", "succeeded"),
            ("payment_id", "!=", False),
        ], order="id desc", limit=2)
        if len(attempts) > 1:
            raise UserError(_(
                "La venta tiene más de un Checkout Payment exitoso; concilie la duplicidad antes de devolver."
            ))
        return attempts

    def _timbro_refund_fiscal_lines(self):
        self.ensure_one()
        linked = self.lines.filtered("refunded_orderline_id")
        return linked.filtered(
            lambda line: not (
                line.timbro_checkout_tip
                or getattr(line.refunded_orderline_id, "timbro_checkout_tip", False)
            )
        )

    def _timbro_refund_correction_kind(self):
        """Cancel when this note exhausts the original fiscal quantities."""
        self.ensure_one()
        original = self.refunded_order_id
        if not original:
            return "correct_amounts"
        original_lines = original.lines.filtered(lambda line: not line.timbro_checkout_tip)
        for line in original_lines:
            if line.product_uom_id.compare(line.refunded_qty, abs(line.qty)) != 0:
                return "correct_amounts"
        return "cancel"

    def _timbro_queue_checkout_refund(self):
        """Persist Checkout refund work after native invoice posting, without I/O."""
        Refund = self.env["pos_timbro.checkout_refund"]
        for order in self.filtered(lambda record: record.is_refund and record.account_move):
            method = order.config_id.checkout_payment_method_id
            payments = order.payment_ids.filtered(lambda payment: not payment.is_change)
            if not method or not payments or any(payment.payment_method_id != method for payment in payments):
                continue
            attempt = order.refunded_order_id._timbro_checkout_succeeded_attempt()
            if attempt:
                Refund._create_for_attempt(attempt, order)

    def _timbro_checkout_source_attempt(self):
        self.ensure_one()
        attempt = self.checkout_attempt_id
        if (
            attempt
            and attempt.state in ("reconciling", "succeeded")
            and attempt.payment_status == "succeeded"
            and attempt.payment_id
            and attempt.source_id
            and attempt.source_version
        ):
            return attempt
        return self.env["pos_timbro.checkout_attempt"]

    def _generate_pos_order_invoice(self):
        carries_source = any(order._timbro_checkout_source_attempt() for order in self)
        invoice = super(PosOrder, self.with_context(
            l10n_do_timbro_internal_projection=carries_source,
            l10n_do_timbro_hold_unreconciled_totals=True,
        ))._generate_pos_order_invoice()
        self._timbro_queue_checkout_refund()
        return invoice

    def _prepare_invoice_vals(self):
        vals = super()._prepare_invoice_vals()
        if len(self) == 1 and self.config_id.timbro_enabled:
            if self.is_refund:
                original = self.refunded_order_id
                if (
                    not original or not original.account_move
                    or original.account_move.timbro_operation_status not in {"accepted", "accepted_with_findings"}
                ):
                    raise ValidationError(_(
                        "La nota E34 solo puede prepararse desde una devolución POS enlazada a una operación aceptada."
                    ))
                fiscal_lines = self._timbro_refund_fiscal_lines()
                if fiscal_lines:
                    document_type = self.env["l10n_latam.document.type"]._timbro_for_code("34")
                    vals.update({
                        "l10n_latam_document_type_id": document_type.id,
                        "reversed_entry_id": original.account_move.id,
                        "timbro_adjustment_correction": self._timbro_refund_correction_kind(),
                        "timbro_adjustment_reason": self.pos_reference or self.name,
                    })
                else:
                    vals.update({
                        "l10n_latam_document_type_id": False,
                        "reversed_entry_id": original.account_move.id,
                    })
                return vals
            document_type = self.env["l10n_latam.document.type"]._timbro_for_code(self.timbro_document_code)
            vals["l10n_latam_document_type_id"] = document_type.id
            if self.timbro_document_code == "45":
                vals.update({
                    "timbro_government_entity_kind": self.timbro_government_entity_kind,
                    "timbro_government_authority_reference": self.timbro_government_authority_reference,
                })
            elif self.timbro_document_code == "44":
                vals.update({
                    "timbro_special_regime_basis_kind": self.timbro_special_regime_basis_kind,
                    "timbro_special_regime_authority_reference": self.timbro_special_regime_authority_reference,
                })
            elif self.timbro_document_code == "46":
                vals.update({
                    "timbro_exporter_kind": self.timbro_exporter_kind,
                    "timbro_export_authority_reference": self.timbro_export_authority_reference,
                })
            source_attempt = self._timbro_checkout_source_attempt()
            if source_attempt:
                vals.update({
                    "timbro_source_id": source_attempt.source_id,
                    "timbro_source_version": source_attempt.source_version,
                })
            attempt = self.checkout_attempt_id
            fiscal_recipient = (
                (attempt.payment_projection or {}).get("fiscalRecipient")
                if attempt and attempt.payment_projection
                else None
            )
            if fiscal_recipient:
                vals["timbro_checkout_fiscal_recipient"] = fiscal_recipient
        return vals

    def _prepare_account_move_line_data(self, aggregate=True):
        values = super()._prepare_account_move_line_data(aggregate=aggregate)
        for entry in values:
            pos_line = (entry.get("metadata") or {}).get("line")
            if pos_line and pos_line.timbro_checkout_tip:
                entry["account.move.line"]["timbro_checkout_tip"] = True
        return values


class PosOrderLine(models.Model):
    _inherit = "pos.order.line"

    timbro_checkout_tip = fields.Boolean(string="Propina Checkout", readonly=True, copy=False)
    timbro_checkout_tip_attempt_id = fields.Many2one(
        "pos_timbro.checkout_attempt", string="Intento de propina Checkout", readonly=True, copy=False,
        ondelete="restrict", check_company=True,
    )

    def _prepare_refund_data(self, refund_order):
        values = super()._prepare_refund_data(refund_order)
        if self.timbro_checkout_tip:
            values.update({
                "timbro_checkout_tip": True,
                "timbro_checkout_tip_attempt_id": self.timbro_checkout_tip_attempt_id.id,
            })
        return values

    def write(self, vals):
        if not self.env.context.get("timbro_checkout_internal"):
            if any(line.order_id._timbro_checkout_active_attempt() for line in self):
                raise UserError(_("Las líneas no se pueden modificar mientras Checkout tiene una autorización activa."))
        return super().write(vals)

    def unlink(self):
        if any(line.order_id._timbro_checkout_active_attempt() for line in self):
            raise UserError(_("Las líneas no se pueden eliminar mientras Checkout tiene una autorización activa."))
        return super().unlink()


class PosPayment(models.Model):
    _inherit = "pos.payment"

    timbro_checkout_allocation_id = fields.Char(string="Asignación Checkout", readonly=True, copy=False, index=True)
    _checkout_allocation_unique = models.Constraint(
        "unique(timbro_checkout_allocation_id)", "Una asignación Checkout solo puede crear un pago POS.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.context.get("timbro_checkout_internal"):
            order_ids = {vals.get("pos_order_id") for vals in vals_list if vals.get("pos_order_id")}
            orders = self.env["pos.order"].browse(list(order_ids)).exists()
            if any(order._timbro_checkout_active_attempt() for order in orders):
                raise UserError(_("Los pagos no se pueden modificar mientras Checkout tiene una autorización activa."))
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.context.get("timbro_checkout_internal") and any(payment.pos_order_id._timbro_checkout_active_attempt() for payment in self):
            raise UserError(_("Los pagos no se pueden modificar mientras Checkout tiene una autorización activa."))
        return super().write(vals)

    def unlink(self):
        if not self.env.context.get("timbro_checkout_internal") and any(payment.pos_order_id._timbro_checkout_active_attempt() for payment in self):
            raise UserError(_("Los pagos no se pueden eliminar mientras Checkout tiene una autorización activa."))
        return super().unlink()


class AccountMoveLine(models.Model):
    _inherit = "account.move.line"

    timbro_checkout_tip = fields.Boolean(
        string="Propina voluntaria Checkout", readonly=True, copy=False,
        help="Línea contable de propina Checkout excluida del contenido fiscal declarado.",
    )


class AccountMove(models.Model):
    _inherit = "account.move"

    timbro_checkout_fiscal_recipient = fields.Json(
        string="Destinatario fiscal retenido por Checkout",
        readonly=True,
        copy=False,
        help="Selección fiscal validada antes del pago; se conserva separada del contacto comercial de Odoo.",
    )

    def _timbro_requires_posting_readiness(self):
        return not self.sudo().pos_order_ids and super()._timbro_requires_posting_readiness()

    def _timbro_invoice_lines(self):
        """Exclude Checkout voluntary tips before the fiscal mapper sees them."""
        return super()._timbro_invoice_lines().filtered(lambda line: not line.timbro_checkout_tip)

    def _timbro_snapshot(self):
        snapshot = super()._timbro_snapshot()
        for move in self:
            if move != self or not snapshot.get("lines"):
                continue
            tip_lines = move.invoice_line_ids.filtered(lambda line: line.timbro_checkout_tip)
            if tip_lines:
                for line in tip_lines:
                    computed = move._timbro_tax_totals(line)
                    snapshot["amount_untaxed"] = move.currency_id.round(snapshot["amount_untaxed"] - computed["total_excluded"])
                    snapshot["amount_tax"] = move.currency_id.round(
                        snapshot["amount_tax"] - computed["total_included"] + computed["total_excluded"]
                    )
                    snapshot["amount_total"] = move.currency_id.round(snapshot["amount_total"] - computed["total_included"])
            checkout_allocations = move.pos_order_ids.mapped(
                "checkout_attempt_id.allocation_ids"
            )
            if checkout_allocations:
                payment_entries = [
                    {
                        "method": dgii_payment_method_for_summary(
                            allocation.payment_method_summary
                        ),
                        "amount": allocation.amount,
                    }
                    for allocation in checkout_allocations
                ]
            else:
                payments = move.pos_order_ids.mapped("payment_ids").filtered("amount")
                payment_entries = [
                    {
                        "method": payment.payment_method_id.timbro_dgii_payment_form,
                        "amount": payment.amount,
                    }
                    for payment in payments
                ]
                rounding = move._timbro_cash_rounding()
                cash_rounding = move.currency_id.round(rounding["untaxed"] + rounding["tax"])
                cash_methods = set(payments.filtered(lambda payment: payment.payment_method_id.type == "cash").mapped(
                    "payment_method_id.timbro_dgii_payment_form"
                ))
                if cash_rounding and len(cash_methods) == 1:
                    payment_entries.append({"method": cash_methods.pop(), "amount": -cash_rounding})
            try:
                fiscal_allocations = reconciled_fiscal_payment_allocations(
                    payment_entries,
                    snapshot["amount_total"],
                )
            except PaymentProjectionError as error:
                raise UserError(_(
                    "Los pagos de la orden no se pueden representar en la tabla fiscal: %(error)s",
                    error=str(error),
                )) from error
            if fiscal_allocations:
                snapshot["payment_allocations"] = fiscal_allocations
            fiscal = move.timbro_checkout_fiscal_recipient or {}
            buyer = fiscal.get("buyer") or {}
            if buyer.get("identityKind") == "domestic":
                snapshot["buyer"] = {
                    "legal_name": buyer.get("legalName"),
                    "tax_id": buyer.get("taxId"),
                    "email": buyer.get("email"),
                    "address": buyer.get("address"),
                }
            elif buyer.get("identityKind") == "foreign":
                snapshot["buyer"] = {
                    "identity_kind": "foreign",
                    "foreign_identifier": buyer.get("foreignId"),
                    "legal_name": buyer.get("legalName"),
                }
        return snapshot
