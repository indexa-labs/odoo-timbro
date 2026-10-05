# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import json
import re
from decimal import Decimal

from odoo import api, fields, models
from odoo.addons.l10n_do_timbro.models.mapping import (
    HELD_FOR_REVIEW_ERROR_CODES,
    MappingError,
    build_issue_request,
    check_fiscal_totals,
    discounted_unit_price,
    request_source_coordinate,
)
from odoo.exceptions import AccessError, UserError, ValidationError

from .payment_projection import (
    PaymentProjectionError,
    reconciled_fiscal_payment_allocations,
)
from .pos_config import CONSUMER_IDENTITY_THRESHOLD_DOP, ORDINARY_DOCUMENT_CODES

GOVERNMENT_ENTITY_KINDS = frozenset(
    {
        "central_government",
        "decentralized_or_autonomous",
        "social_security",
        "other_noncommercial_government",
    }
)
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


def _document_code_for_partner(partner):
    return "31" if partner._timbro_has_domestic_tax_id() else "32"


def _is_explicit_reference(value):
    return isinstance(value, str) and bool(value.strip())


def _has_foreign_identifier(partner):
    return (
        partner._timbro_is_foreign_buyer() and bool(partner.vat) and len(partner.vat) <= FOREIGN_IDENTIFIER_MAX_LENGTH
    )


def _special_regime_issue(partner, basis_kind, authority_reference):
    buyer_kind = partner.commercial_partner_id.timbro_e44_buyer_kind
    if not buyer_kind:
        return partner.env._("El tipo E44 requiere un cliente marcado como comprador de regímenes especiales.")
    if buyer_kind == "domestic" and not (
        partner._timbro_has_domestic_tax_id() and DOMESTIC_TAX_ID_RE.fullmatch(_normalized_domestic_tax_id(partner.vat))
    ):
        return partner.env._("El tipo E44 para un contribuyente dominicano requiere su RNC o cédula.")
    if buyer_kind == "foreign_diplomat" and not _has_foreign_identifier(partner):
        return partner.env._(
            "El tipo E44 para un diplomático requiere un cliente con identidad extranjera y su identificación."
        )
    if basis_kind not in SPECIAL_REGIME_BASIS_KINDS or not _is_explicit_reference(authority_reference):
        return partner.env._("El tipo E44 requiere una base legal y referencia de autoridad explícitas.")
    return False


def _export_issue(partner, exporter_kind, authority_reference):
    if not _has_foreign_identifier(partner):
        return partner.env._("El tipo E46 requiere un cliente del exterior con su identificación.")
    if exporter_kind not in EXPORTER_KINDS or not _is_explicit_reference(authority_reference):
        return partner.env._("El tipo E46 requiere la clasificación de exportador y la referencia de autoridad.")
    return False


def _line_taxes_fit(taxes, code):
    base_taxes = taxes.filtered("l10n_do_fiscal_tax_treatment")
    additional_taxes = taxes - base_taxes
    if base_taxes.mapped("l10n_do_fiscal_tax_treatment") != [REQUIRED_LINE_TREATMENTS[code]]:
        return False
    if code == "44":
        return all(
            tax.timbro_special_regime_additional_code and tax.l10n_do_fiscal_additional_tax == "none"
            for tax in additional_taxes
        )
    return not additional_taxes


def _normalized_domestic_tax_id(value):
    return re.sub(r"[- ]", "", str(value or ""))


class PosOrder(models.Model):
    _name = "pos.order"
    _inherit = ["pos.order", "l10n_do_timbro.fiscal_projection"]

    l10n_do_pos_fiscal_family = fields.Selection(
        selection_add=[("e", "E-series (e-CF)")],
        ondelete={"e": "set null"},
    )

    _timbro_additional_projected_fields = frozenset({"timbro_source_id", "timbro_source_version"})

    timbro_source_id = fields.Char(string="Referencia enviada a Timbro", readonly=True, copy=False, index=True)
    timbro_source_version = fields.Char(
        string="Versión enviada a Timbro",
        readonly=True,
        copy=False,
        default="v1",
    )

    @api.model
    @api.model
    def _timbro_projection_module_names(self):
        return (*super()._timbro_projection_module_names(), "pos_timbro")

    timbro_document_code = fields.Selection(
        selection=[
            ("31", "Factura de Crédito Fiscal (E31)"),
            ("32", "Factura de Consumo (E32)"),
            ("34", "Nota de Crédito (E34)"),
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
    timbro_receipt_fiscal_number = fields.Char(
        string="e-NCF del comprobante",
        compute="_compute_timbro_receipt_fiscal_number",
        readonly=True,
        copy=False,
    )

    @api.depends(
        "state",
        "l10n_do_pos_fiscal_family",
        "account_move",
        "account_move.timbro_source_id",
        "account_move.timbro_source_version",
        "account_move.timbro_operation_id",
        "account_move.timbro_operation_status",
        "account_move.timbro_fiscal_number",
        "account_move.timbro_accepted_at",
        "account_move.timbro_signed_document_sha256",
        "timbro_source_version",
        "timbro_operation_id",
        "timbro_operation_status",
        "timbro_fiscal_number",
        "timbro_accepted_at",
        "timbro_source_id",
        "timbro_signed_document_sha256",
    )
    def _compute_timbro_fiscal_state(self):
        for order in self:
            if order.state not in ("paid", "done"):
                order.timbro_fiscal_state = False
            elif order.l10n_do_pos_fiscal_family != "e":
                order.timbro_fiscal_state = "commercial_paid"
            else:
                status = (
                    order.timbro_operation_status
                    if order.timbro_source_id
                    else order.account_move.timbro_operation_status
                )
                if status in {"accepted", "accepted_with_findings"}:
                    order.timbro_fiscal_state = (
                        "fiscal_issued" if order._timbro_has_accepted_fiscal_identity() else "fiscal_pending"
                    )
                elif status == "outcome_unknown":
                    order.timbro_fiscal_state = "fiscal_unknown"
                elif status in {"rejected", "authority_rejected", "intervention_required", "blocked"}:
                    order.timbro_fiscal_state = "action_required"
                else:
                    order.timbro_fiscal_state = "fiscal_pending"

    def _timbro_has_accepted_fiscal_identity(self):
        self.ensure_one()
        projection = self if self.timbro_source_id else self.account_move
        return bool(
            projection
            and projection.timbro_source_id
            and projection.timbro_source_version
            and projection.timbro_operation_id
            and projection.timbro_fiscal_number
            and projection.timbro_accepted_at
            and projection.timbro_signed_document_sha256
        )

    def _l10n_do_pos_fiscal_route_is_unresolved(self):
        self.ensure_one()
        if self.l10n_do_pos_fiscal_family != "e" or self.state not in {"draft", "paid", "done", "invoiced"}:
            return super()._l10n_do_pos_fiscal_route_is_unresolved()

        projection = self if self.timbro_source_id else self.account_move
        accepted = bool(projection and projection.timbro_operation_status in {"accepted", "accepted_with_findings"})
        return not (accepted and self._timbro_has_accepted_fiscal_identity())

    @api.depends(
        "timbro_fiscal_state",
        "timbro_source_id",
        "timbro_fiscal_number",
        "account_move",
        "account_move.timbro_fiscal_number",
    )
    def _compute_timbro_receipt_fiscal_number(self):
        for order in self:
            if order.timbro_fiscal_state != "fiscal_issued":
                order.timbro_receipt_fiscal_number = False
            elif order.timbro_source_id:
                order.timbro_receipt_fiscal_number = order.timbro_fiscal_number
            else:
                order.timbro_receipt_fiscal_number = order.account_move.timbro_fiscal_number

    def _timbro_pos_source_identity(self):
        self.ensure_one()
        if self.timbro_source_id:
            return self.timbro_source_id
        company = self.company_id
        connection = company.timbro_source_connection_id or "unbound"
        return f"odoo:{company.id}:{company.timbro_environment}:{connection}:pos.order:{self.uuid or self.id}"

    def _timbro_pos_line_snapshot(self, line):
        if line.qty <= 0:
            raise MappingError(
                "invalid_quantity",
                "La cantidad de una línea POS debe ser mayor que cero",
                "Corrige la cantidad e inténtalo otra vez.",
            )
        if line.discount < 0 or line.discount > 100:
            raise MappingError(
                "discount_invalid",
                "El descuento de una línea POS debe estar entre 0 % y 100 %",
                "Corrige el descuento e inténtalo otra vez.",
            )

        taxes = line.tax_ids_after_fiscal_position
        additional_taxes = taxes.filtered(
            lambda tax: tax.l10n_do_fiscal_additional_tax != "none" or tax.timbro_special_regime_additional_code
        )
        if any(tax.timbro_special_regime_additional_code for tax in additional_taxes):
            raise MappingError(
                "additional_tax_unsupported",
                "Los códigos adicionales de E44 no se admiten en esta venta E32",
                "Quita el código adicional de la línea e inténtalo otra vez.",
            )
        legal_taxes = additional_taxes.filtered(lambda tax: tax.l10n_do_fiscal_additional_tax == "legal_tip")
        if len(legal_taxes) > 1 or len(additional_taxes) != len(legal_taxes):
            raise MappingError(
                "additional_tax_unsupported",
                "Una línea POS solo admite una propina legal adicional",
                "Deja una sola propina legal por línea o quita el impuesto adicional.",
            )
        base_taxes = taxes - additional_taxes
        treatments = base_taxes.mapped("l10n_do_fiscal_tax_treatment")
        treatment = treatments[0] if len(treatments) == 1 else None
        if not base_taxes or not treatment:
            raise MappingError(
                "tax_treatment_missing",
                f"La línea «{line.full_product_name or line.product_id.display_name}» "
                "necesita un tratamiento fiscal para la DGII",
                "Configura un impuesto con tratamiento fiscal Timbro en la línea e inténtalo otra vez.",
            )

        legal_tip = bool(legal_taxes)
        if legal_tip:
            legal_tax = legal_taxes[0]
            if self.currency_id.name != "DOP":
                raise MappingError(
                    "legal_tip_foreign_currency",
                    "La propina legal solo se admite en ventas en pesos dominicanos",
                    "Usa DOP o quita la propina legal e inténtalo otra vez.",
                )
            if len(base_taxes) != 1 or treatment not in {"itbis_18", "itbis_16", "zero_rated", "exempt"}:
                raise MappingError(
                    "legal_tip_base_unsupported",
                    "La propina legal necesita una línea con un solo impuesto base admitido",
                    "Usa ITBIS 18 %, ITBIS 16 %, tasa cero o exento junto a la propina legal.",
                )
            if (
                legal_tax.amount_type != "percent"
                or Decimal(str(legal_tax.amount)) != Decimal("10")
                or legal_tax.price_include
                or legal_tax.include_base_amount
                or legal_tax.type_tax_use != "sale"
            ):
                raise MappingError(
                    "legal_tip_configuration_invalid",
                    "La propina legal debe ser un impuesto de venta del 10 % no incluido en el precio",
                    "Configura la propina legal como impuesto del 10 % sin incluirla en el precio ni en la base.",
                )

        discounted_unit = line.price_unit * (1 - line.discount / 100)
        computed = taxes.compute_all(
            discounted_unit,
            currency=self.currency_id,
            quantity=line.qty,
            product=line.product_id,
            partner=self.partner_id,
        )
        if treatment == "non_billable" and not self.currency_id.is_zero(
            computed["total_included"] - computed["total_excluded"]
        ):
            raise MappingError(
                "non_billable_tax_mismatch",
                "Una línea no facturable no puede llevar impuestos",
                "Usa un impuesto de tasa cero en esa línea.",
            )

        description = line.full_product_name or line.product_id.display_name
        unit_price, exact_price = discounted_unit_price(line.price_unit, line.discount)
        return {
            "source_line_id": line.uuid or line.id,
            "description": description,
            "item_kind": "service" if line.product_id.type == "service" else "good",
            "measurement_unit": "unit",
            "quantity": line.qty,
            "unit_price": unit_price,
            "exact_unit_price": exact_price,
            "tax_included": treatment in {"itbis_18", "itbis_16"} and all(base_taxes.mapped("price_include")),
            "tax_treatment": treatment,
            "additional_tax": "legal_tip" if legal_tip else None,
        }

    def _timbro_pos_snapshot(self):
        self.ensure_one()
        if self.l10n_do_pos_fiscal_family != "e":
            raise UserError(self.env._("Direct POS fiscal issuance is available only for E-series POS sales."))
        if self.timbro_document_code != "32" or self.is_refund:
            raise MappingError(
                "pos_source_unsupported",
                "La emisión directa desde POS solo admite ventas E32 ordinarias",
                "Usa la factura de la venta para los demás tipos de comprobante.",
            )
        if self.state not in {"paid", "done"} or self.is_singly_invoiced:
            raise MappingError(
                "pos_source_state_invalid",
                "La venta POS necesita estar pagada y no tener una factura",
                "Confirma el pago de la venta o usa su factura como origen fiscal.",
            )
        if not self.lines:
            raise MappingError(
                "empty_invoice",
                "El comprobante E32 necesita al menos una línea",
                "Añade una línea e inténtalo otra vez.",
            )

        fiscal_lines = []
        native_total = Decimal(str(self.amount_total))
        native_tax = Decimal(str(self.amount_tax))
        non_billable_net = Decimal("0")
        non_billable_total = Decimal("0")
        for line in self.lines:
            fiscal_line = self._timbro_pos_line_snapshot(line)
            if fiscal_line["tax_treatment"] == "non_billable":
                non_billable_net += Decimal(str(line.price_subtotal))
                non_billable_total += Decimal(str(line.price_subtotal_incl))
            fiscal_lines.append(fiscal_line)

        currency = self.currency_id
        # POS order-level tax is authoritative when Odoo rounds a shared tax bucket
        # globally; summed line subtotals can differ by a cent from that total.
        amount_untaxed = currency.round(float(native_total - native_tax - non_billable_net))
        amount_total = currency.round(float(native_total - non_billable_total))
        amount_tax = currency.round(float(native_tax))
        currency_code = currency.name
        exchange_rate = None
        if currency_code != "DOP":
            if self.company_id.currency_id.name != "DOP":
                raise MappingError(
                    "company_currency_unsupported",
                    "Timbro necesita que la moneda del negocio sea DOP",
                    "Cambia la moneda del negocio a DOP e inténtalo otra vez.",
                )
            exchange_rate = currency._get_conversion_rate(
                currency,
                self.company_id.currency_id,
                self.company_id,
                fields.Date.to_date(self.date_order) or fields.Date.context_today(self),
            )

        payment_entries = [
            {
                "method": payment.payment_method_id.timbro_dgii_payment_form,
                "amount": payment.amount,
            }
            for payment in self.payment_ids.filtered("amount")
        ]
        try:
            payment_allocations = reconciled_fiscal_payment_allocations(payment_entries, amount_total)
        except PaymentProjectionError as error:
            raise UserError(
                self.env._(
                    "Los pagos de la orden no se pueden representar en la tabla fiscal: %(error)s",
                    error=str(error),
                )
            ) from error

        buyer = self.env["account.move"]._timbro_buyer_snapshot(self.partner_id)
        return {
            "source_id": self._timbro_pos_source_identity(),
            "source_version": self.timbro_source_version or "v1",
            "document_type": "32",
            "currency": currency_code,
            "exchange_rate": exchange_rate,
            "buyer": buyer,
            "internal_invoice_number": self.pos_reference or self.name,
            "internal_order_number": self.id,
            "tax_rounding_method": self.company_id.tax_calculation_rounding_method,
            "amount_untaxed": amount_untaxed,
            "amount_tax": amount_tax,
            "amount_total": amount_total,
            "amount_non_billable": currency.round(float(non_billable_total)),
            "issued_on": fields.Date.to_date(self.date_order),
            "signed_at": fields.Datetime.now(),
            "income_type": self.l10n_do_fiscal_income_type,
            "payment_type": "1",
            "payment_allocations": payment_allocations,
            "lines": fiscal_lines,
        }

    def _timbro_pos_issue_request(self, *, reconcile_totals=True):
        self.ensure_one()
        if self.is_refund:
            snapshot = self._timbro_direct_refund_snapshot()
            if snapshot is None:
                raise UserError(self.env._("Esta devolución no tiene líneas fiscales para emitir una nota E34 POS."))
        else:
            snapshot = self._timbro_pos_snapshot()
        if reconcile_totals:
            check_fiscal_totals(snapshot)
        return build_issue_request(snapshot, reconcile_totals=reconcile_totals)

    def _timbro_enqueue_pos_issue(self):
        Outbox = self.env["l10n_do_timbro.outbox"].sudo()
        for order in self:
            order.check_access("write")
            if not order.try_lock_for_update(allow_referencing=True):
                raise UserError(self.env._("La venta POS se está procesando. Inténtalo otra vez en unos segundos."))
            order.invalidate_recordset()
            if order.is_refund:
                order.refunded_order_id._timbro_direct_e32_source_outbox()
            held = None
            try:
                request = order._timbro_pos_issue_request()
            except MappingError as error:
                if error.code not in HELD_FOR_REVIEW_ERROR_CODES:
                    raise UserError(
                        self.env._("%(message)s. %(action)s", message=str(error), action=error.action)
                    ) from error
                held = error
                request = order._timbro_pos_issue_request(reconcile_totals=False)

            outbox = Outbox._create_from_pos_order(order, request)
            source_id, _source_version = request_source_coordinate(request)
            projection = {
                "timbro_source_id": source_id,
                "timbro_source_version": outbox.source_version,
            }
            if order.timbro_operation_status in {False, "not_queued", "queued"}:
                projection["timbro_operation_status"] = "queued"
            order.sudo().with_context(l10n_do_timbro_internal_projection=True).write(projection)
            if held:
                outbox._hold_for_review(held)

    @api.model
    def _timbro_payment_values(self, order, session, config):
        allowed_methods = session.payment_method_ids & config.payment_method_ids
        for command in order.get("payment_ids", []):
            if len(command) < 3 or command[0] not in (0, 1):
                continue
            payment_method_id = command[2].get("payment_method_id")
            payment_method = self.env["pos.payment.method"].browse(payment_method_id).exists()
            if not payment_method:
                raise ValidationError(self.env._("El método de pago de la orden POS no existe."))
            if payment_method.company_id != config.company_id or payment_method not in allowed_methods:
                raise ValidationError(
                    self.env._("El método de pago no pertenece a la sesión y configuración POS autoritativas.")
                )

    @api.model
    def _timbro_authoritative_session(self, order):
        session = self.env["pos.session"].browse(order.get("session_id") or 0).exists()
        if not session:
            raise ValidationError(self.env._("La sesión POS de la orden no existe."))
        client_config_id = order.get("config_id")
        if client_config_id and int(client_config_id) != session.config_id.id:
            raise ValidationError(self.env._("La configuración POS enviada no coincide con la sesión POS."))
        client_company_id = order.get("company_id")
        if client_company_id and int(client_company_id) != session.company_id.id:
            raise AccessError(self.env._("La empresa enviada no coincide con la sesión POS."))
        return session, session.config_id

    @api.model
    def _timbro_prepare_order(self, order):
        session, config = self._timbro_authoritative_session(order)
        order["company_id"] = session.company_id.id
        if session.l10n_do_pos_fiscal_family != "e":
            return order
        refund_candidate = bool(order.get("is_refund")) or any(
            line[0] in (0, 1) and line[2].get("refunded_orderline_id")
            for line in order.get("lines", [])
            if len(line) > 2
        )
        self._timbro_payment_values(order, session, config)
        anonymous_partner = config.company_id.timbro_final_consumer_partner_id
        if not anonymous_partner:
            raise ValidationError(self.env._("Configure el consumidor final anónimo antes de usar este POS."))
        partner_id = order.get("partner_id") or anonymous_partner.id
        partner = self.env["res.partner"].browse(partner_id).exists()
        if not partner or (partner.company_id and partner.company_id != config.company_id):
            raise ValidationError(self.env._("El comprador de la orden POS no pertenece a la empresa del POS."))
        if not order.get("partner_id"):
            order["partner_id"] = anonymous_partner.id
        if anonymous_partner.vat:
            raise ValidationError(self.env._("El consumidor final anónimo no puede tener identificador fiscal."))
        if refund_candidate:
            order["is_refund"] = True
            requested_refund_code = order.get("timbro_document_code")
            if requested_refund_code not in (False, None, "", "34"):
                raise ValidationError(
                    self.env._("Una devolución POS nativa no permite elegir un código fiscal ordinario.")
                )
            self._timbro_clear_other_eligibility(order, None)
            refunded_line_ids = [
                command[2].get("refunded_orderline_id")
                for command in order.get("lines", [])
                if len(command) > 2 and command[0] in (0, 1) and command[2].get("refunded_orderline_id")
            ]
            refunded_lines = self.env["pos.order.line"].browse(refunded_line_ids).exists()
            refund_origins = refunded_lines.mapped("order_id")
            if len(refund_origins) == 1:
                original = refund_origins.ensure_one()
                if original._timbro_direct_e32_source_outbox():
                    order["timbro_document_code"] = "34"
            if requested_refund_code == "34" and order.get("timbro_document_code") != "34":
                raise ValidationError(self.env._("El tipo E34 solo se asigna a una devolución fiscal POS aceptada."))
            order["to_invoice"] = True
            return order
        code = order.get("timbro_document_code") or _document_code_for_partner(partner)
        if code not in ORDINARY_DOCUMENT_CODES:
            raise ValidationError(self.env._("El tipo de comprobante POS no está habilitado para este flujo."))
        self._timbro_clear_other_eligibility(order, code)
        if code in {"31", "45"} and not partner._timbro_has_domestic_tax_id():
            raise ValidationError(
                self.env._("El tipo E%(code)s requiere seleccionar un cliente con RNC o cédula.", code=code)
            )
        if code == "45" and (
            order.get("timbro_government_entity_kind") not in GOVERNMENT_ENTITY_KINDS
            or not isinstance(order.get("timbro_government_authority_reference"), str)
            or not order["timbro_government_authority_reference"].strip()
        ):
            raise ValidationError(
                self.env._(
                    "El tipo E45 requiere una clasificación gubernamental y referencia de autoridad "
                    "explícitas antes de cobrar."
                )
            )
        issue = self._timbro_eligibility_issue(code, partner, order)
        if issue:
            raise ValidationError(issue)
        order["timbro_document_code"] = code
        has_pay_later = any(
            command[0] in (0, 1)
            and len(command) > 2
            and self.env["pos.payment.method"].browse(command[2].get("payment_method_id")).type == "pay_later"
            for command in order.get("payment_ids", [])
        )
        if code == "32" and not has_pay_later:
            order["to_invoice"] = bool(order.get("to_invoice"))
        else:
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
        if code == "44":
            return self.env._("El tipo E44 requiere un impuesto exento en todas las líneas.")
        return self.env._("El tipo E46 requiere ITBIS tasa cero en todas las líneas, sin impuestos adicionales.")

    def _timbro_validate_persisted_payment_methods(self):
        for order in self:
            session = order.session_id
            allowed_methods = session.payment_method_ids & order.config_id.payment_method_ids
            for payment in order.payment_ids:
                method = payment.payment_method_id
                if method.company_id != order.company_id or method not in allowed_methods:
                    raise ValidationError(
                        self.env._(
                            "El método de pago persistido no pertenece a la sesión y configuración POS autoritativas."
                        )
                    )

    def _timbro_validate_persisted_order(self):
        for order in self.filtered(lambda record: record.l10n_do_pos_fiscal_family == "e"):
            order._compute_prices()
            if not order._is_pos_order_paid():
                raise UserError(self.env._("La orden POS no está totalmente pagada después de recalcular sus totales."))
            config = order.config_id
            partner = order.partner_id
            if not partner or (partner.company_id and partner.company_id != order.company_id):
                raise ValidationError(self.env._("La orden POS no tiene un comprador válido para su empresa."))
            if order.is_refund:
                original = order.refunded_order_id
                direct_source = original._timbro_direct_e32_source_outbox() if original else False
                invoice_accepted = bool(
                    original
                    and not direct_source
                    and original.account_move
                    and original.account_move.state == "posted"
                    and original.account_move.timbro_operation_status in {"accepted", "accepted_with_findings"}
                    and original._timbro_has_accepted_fiscal_identity()
                )
                if not direct_source and not invoice_accepted:
                    raise ValidationError(
                        self.env._("La devolución POS requiere una venta original con operación fiscal aceptada.")
                    )
                if order.amount_total >= 0 or not order.lines.filtered("refunded_orderline_id"):
                    raise ValidationError(
                        self.env._("La devolución POS debe tener líneas nativas enlazadas y un total negativo.")
                    )
                order._timbro_validate_persisted_payment_methods()
                continue
            anonymous_partner = config.company_id.timbro_final_consumer_partner_id
            if not anonymous_partner or anonymous_partner.vat:
                raise ValidationError(
                    self.env._("El consumidor final anónimo debe existir y permanecer sin identificador fiscal.")
                )
            if order.timbro_document_code not in ORDINARY_DOCUMENT_CODES:
                raise ValidationError(self.env._("La orden POS no tiene un tipo de comprobante ordinario válido."))
            if order.timbro_document_code in {"31", "45"} and not partner._timbro_has_domestic_tax_id():
                raise ValidationError(
                    self.env._(
                        "El tipo E%(code)s requiere un comprador identificado.",
                        code=order.timbro_document_code,
                    )
                )
            if order.timbro_document_code == "32" and not partner.vat and order._timbro_requires_consumer_identity():
                raise ValidationError(
                    self.env._("Para ventas de RD$250,000 o más, agrega el RNC o la cédula del cliente.")
                )
            if order.timbro_document_code == "45" and (
                order.timbro_government_entity_kind not in GOVERNMENT_ENTITY_KINDS
                or not isinstance(order.timbro_government_authority_reference, str)
                or not order.timbro_government_authority_reference.strip()
            ):
                raise ValidationError(
                    self.env._(
                        "El tipo E45 requiere una clasificación gubernamental y referencia de autoridad explícitas."
                    )
                )
            issue = (
                order._timbro_eligibility_issue(
                    order.timbro_document_code,
                    partner,
                    {
                        field_name: order[field_name]
                        for field_names in ELIGIBILITY_FIELDS.values()
                        for field_name in field_names
                    },
                )
                or order._timbro_line_tax_issue()
            )
            if issue:
                raise ValidationError(issue)
            order._timbro_validate_persisted_payment_methods()

    def _timbro_requires_consumer_identity(self):
        self.ensure_one()
        dop = self.env.ref("base.DOP")
        total_dop = self.currency_id._convert(
            self.amount_total,
            dop,
            self.company_id,
            fields.Date.to_date(self.date_order) or fields.Date.today(),
        )
        return dop.compare_amounts(total_dop, CONSUMER_IDENTITY_THRESHOLD_DOP) >= 0

    def write(self, vals):
        fiscal_identity_fields = {
            "partner_id",
            "fiscal_position_id",
            "to_invoice",
            "timbro_document_code",
            "timbro_government_entity_kind",
            "timbro_government_authority_reference",
            "timbro_special_regime_basis_kind",
            "timbro_special_regime_authority_reference",
            "timbro_exporter_kind",
            "timbro_export_authority_reference",
        }
        requested = fiscal_identity_fields.intersection(vals)
        if requested:
            for order in self.filtered(lambda record: record.state != "draft"):
                current = order._convert_to_write({field: order[field] for field in requested})
                if any(current[field] != (vals[field] or False) for field in requested):
                    raise UserError(self.env._("Los datos fiscales de una orden POS pagada no se pueden modificar."))
        return super().write(vals)

    @api.model
    def _process_order(self, order, existing_order):
        order = self._timbro_prepare_order(order)
        return super()._process_order(order, existing_order)

    def _timbro_pos_source_outbox(self):
        self.ensure_one()
        return self.env["l10n_do_timbro.outbox"].sudo().search([("pos_order_id", "=", self.id)], limit=1)

    def _timbro_direct_e32_source_outbox(self):
        """Return the retained, accepted direct E32 source for this POS sale."""
        self.ensure_one()
        outbox = self._timbro_pos_source_outbox()
        if not outbox:
            if self.timbro_source_id:
                raise ValidationError(self.env._("La referencia fiscal POS no tiene un comprobante retenido."))
            return outbox
        namespace = self.company_id._timbro_source_namespace()
        try:
            request = json.loads(outbox.payload_json)
            if not isinstance(request, dict):
                raise TypeError("The retained Invoice request is not an object")
            source = request.get("source")
            invoice_items = request.get("items")
            payment_terms = request.get("paymentTerms")
        except (TypeError, ValueError, KeyError) as error:
            raise ValidationError(
                self.env._("El comprobante original POS no conserva su solicitud fiscal completa.")
            ) from error
        if (
            self.is_refund
            or self.l10n_do_pos_fiscal_family != "e"
            or self.timbro_document_code != "32"
            or self.state not in {"paid", "done"}
            or outbox.company_id != self.company_id
            or outbox.pos_order_id != self
            or outbox.move_id
            or outbox.source_id != self.timbro_source_id
            or outbox.source_version != self.timbro_source_version
            or request.get("invoiceReference") != outbox.source_id
            or not isinstance(source, dict)
            or source.get("id") != outbox.source_id
            or str(source.get("version")) != str(outbox.source_version)
            or request.get("type") != "E32"
            or request.get("currency") != "DOP"
            or request.get("foreignCurrency")
            or not isinstance(invoice_items, list)
            or not invoice_items
            or not isinstance(payment_terms, dict)
            or payment_terms.get("type") != "immediate"
            or any(getattr(outbox, field_name) != value for field_name, value in namespace.items())
        ):
            raise ValidationError(self.env._("La venta original no es una fuente E32 directa de esta empresa."))
        if (
            self.timbro_operation_status not in {"accepted", "accepted_with_findings"}
            or not self._timbro_has_accepted_fiscal_identity()
            or outbox.operation_id != self.timbro_operation_id
            or not re.fullmatch(r"E32[0-9]{10}", self.timbro_fiscal_number or "")
        ):
            raise ValidationError(
                self.env._("La operación fiscal original E32 debe estar aceptada antes de la devolución.")
            )
        return outbox

    def _timbro_direct_refund_snapshot(self):
        """Build an E34 from the accepted E32 request and native returned quantities."""
        self.ensure_one()
        original = self.refunded_order_id
        if not self.is_refund or not original:
            return None
        original_outbox = original._timbro_direct_e32_source_outbox()
        if not original_outbox:
            return None
        if (
            self.l10n_do_pos_fiscal_family != "e"
            or self.company_id != original.company_id
            or self.config_id != original.config_id
            or self.session_id.company_id != original.company_id
            or self.currency_id != original.currency_id
            or self.currency_id.name != "DOP"
            or self.partner_id.commercial_partner_id != original.partner_id.commercial_partner_id
            or original.is_refund
            or original.l10n_do_pos_fiscal_family != "e"
        ):
            raise ValidationError(
                self.env._(
                    "La devolución E34 debe conservar la empresa, el cliente y la configuración POS de su venta E32."
                )
            )
        try:
            original_request = json.loads(original_outbox.payload_json)
            if not isinstance(original_request, dict):
                raise TypeError("The retained Invoice request is not an object")
            original_items = original_request.get("items")
            if not isinstance(original_items, list):
                raise TypeError("The retained Invoice items are not a list")
        except (TypeError, ValueError, KeyError) as error:
            raise ValidationError(self.env._("La venta original no conserva las líneas fiscales firmadas.")) from error
        wire_buyer = original_request.get("buyer") or {}
        identity_kind = wire_buyer.get("kind", "anonymous")
        if identity_kind not in {"anonymous", "domestic"}:
            raise ValidationError(self.env._("No se admite una devolución E34 para una identidad extranjera en POS."))
        buyer = {"identity_kind": identity_kind}
        if identity_kind == "domestic":
            buyer.update({"tax_id": wire_buyer.get("taxId"), "legal_name": wire_buyer.get("legalName")})

        originals_by_id = {}
        for source_item in original_items:
            if not isinstance(source_item, dict):
                raise ValidationError(
                    self.env._("Las líneas fiscales de la venta original no tienen referencias únicas.")
                )
            source_id = source_item.get("id")
            if not isinstance(source_id, str) or source_id in originals_by_id:
                raise ValidationError(
                    self.env._("Las líneas fiscales de la venta original no tienen referencias únicas.")
                )
            originals_by_id[source_id] = source_item

        source_lines_by_id = {}
        returned_quantity_by_source = {}
        non_billable_net = Decimal("0")
        non_billable_total = Decimal("0")
        fiscal_lines = self._timbro_refund_fiscal_lines()
        for line in self.lines.filtered("refunded_orderline_id"):
            original_line = line.refunded_orderline_id
            if (
                line.order_id != self
                or original_line.order_id != original
                or line.product_id != original_line.product_id
                or line.qty >= 0
                or self.currency_id.compare_amounts(abs(line.price_unit), original_line.price_unit)
                or line.discount != original_line.discount
                or set(line.tax_ids_after_fiscal_position.ids) != set(original_line.tax_ids_after_fiscal_position.ids)
            ):
                raise ValidationError(
                    self.env._("Cada línea de la devolución debe conservar su producto, precio e impuestos originales.")
                )
            source_id = original_line.uuid or str(original_line.id)
            source_item = originals_by_id.get(str(source_id))
            if not source_item or source_item.get("kind") not in {"good", "service"}:
                raise ValidationError(
                    self.env._("Cada línea de la devolución debe corresponder a una línea de la venta E32.")
                )
            source_tax = source_item.get("tax") or {}
            treatment = source_tax.get("kind")
            if treatment not in {"itbis_18", "itbis_16", "zero_rated", "exempt", "non_billable"}:
                treatment = None
            if not treatment:
                raise ValidationError(
                    self.env._("La venta original tiene una clasificación de línea no compatible con E34.")
                )
            quantity = Decimal(str(abs(line.qty)))
            source_quantity = Decimal(str(source_item.get("quantity") or "0"))
            returned_quantity = returned_quantity_by_source.get(str(source_item["id"]), Decimal("0"))
            returned_quantity += quantity
            returned_quantity_by_source[str(source_item["id"])] = returned_quantity
            if quantity <= 0 or returned_quantity > source_quantity:
                raise ValidationError(self.env._("La cantidad devuelta no puede superar la cantidad fiscal original."))
            fiscal_line = {
                "source_line_id": str(source_item["id"]),
                "description": source_item.get("description"),
                "item_kind": source_item["kind"],
                "measurement_unit": str(source_item.get("unit") or "unit"),
                "quantity": quantity,
                "unit_price": source_item.get("unitPrice"),
                "tax_included": source_tax.get("included") is True,
                "tax_treatment": treatment,
                "additional_tax_codes": ["001"] if source_item.get("legalTip") is True else [],
            }
            source_id = fiscal_line["source_line_id"]
            if source_id in source_lines_by_id:
                source_lines_by_id[source_id]["quantity"] += quantity
            else:
                source_lines_by_id[source_id] = fiscal_line
            if treatment == "non_billable":
                non_billable_net += Decimal(str(line.price_subtotal))
                non_billable_total += Decimal(str(line.price_subtotal_incl))
        if not fiscal_lines:
            return None
        source_lines = list(source_lines_by_id.values())

        native_total = Decimal(str(self.amount_total))
        native_tax = Decimal(str(self.amount_tax))
        currency = self.currency_id
        amount_total = currency.round(float(abs(native_total - non_billable_total)))
        amount_tax = currency.round(float(abs(native_tax)))
        amount_untaxed = currency.round(float(abs(native_total - native_tax - non_billable_net)))
        return {
            "source_id": self._timbro_pos_source_identity(),
            "source_version": self.timbro_source_version or "v1",
            "document_type": "34",
            "currency": "DOP",
            "exchange_rate": None,
            "buyer": buyer,
            "internal_invoice_number": self.pos_reference or self.name,
            "internal_order_number": self.id,
            "tax_rounding_method": self.company_id.tax_calculation_rounding_method,
            "amount_untaxed": amount_untaxed,
            "amount_tax": amount_tax,
            "amount_total": amount_total,
            "amount_non_billable": currency.round(float(abs(non_billable_total))),
            "issued_on": fields.Date.to_date(self.date_order),
            "signed_at": fields.Datetime.now(),
            "income_type": original_request.get("incomeType") or "01",
            "payment_type": "1",
            "affected_operation_id": original.timbro_operation_id,
            "original_source_id": original_outbox.source_id,
            "original_source_version": original_outbox.source_version,
            "affected_document_type": "32",
            "adjustment_correction": "correct_amounts",
            "adjustment_reason": self.name or self.pos_reference,
            "lines": source_lines,
        }

    @api.model
    def _timbro_command_ids(self, commands):
        ids = set()
        for command in commands or []:
            if not command:
                continue
            if command[0] == 6:
                ids = set(command[2])
            elif command[0] == 5:
                ids.clear()
            elif command[0] == 4:
                ids.add(command[1])
            elif command[0] == 3:
                ids.discard(command[1])
        return tuple(sorted(ids))

    @api.model
    def _timbro_decimal_signature(self, value):
        number = Decimal(str(value))
        return "0" if not number else format(number.normalize(), "f")

    @api.model
    def _timbro_pos_line_input_signature(self, order_values):
        signatures = []
        for command in order_values:
            if len(command) < 3 or command[0] not in (0, 1):
                return None
            values = command[2]
            required = {"product_id", "qty", "price_unit", "tax_ids"}
            if not required.issubset(values):
                return None
            signatures.append(
                (
                    int(values["product_id"]),
                    self._timbro_decimal_signature(values["qty"]),
                    self._timbro_decimal_signature(values["price_unit"]),
                    self._timbro_decimal_signature(values.get("discount", 0)),
                    self._timbro_command_ids(values["tax_ids"]),
                    int(values.get("refunded_orderline_id") or 0),
                )
            )
        return tuple(sorted(signatures))

    @api.model
    def _timbro_pos_payment_input_signature(self, order_values):
        signatures = []
        for command in order_values:
            if len(command) < 3 or command[0] not in (0, 1):
                return None
            values = command[2]
            if "payment_method_id" not in values or "amount" not in values:
                return None
            signatures.append(
                (
                    int(values["payment_method_id"]),
                    self._timbro_decimal_signature(values["amount"]),
                )
            )
        return tuple(sorted(signatures))

    @api.model
    def _timbro_pos_replay_matches_source(self, values, existing_order):
        currency = existing_order.currency_id
        for key, current in (
            ("amount_total", existing_order.amount_total),
            ("amount_paid", existing_order.amount_paid),
            ("amount_return", existing_order.amount_return),
            ("amount_tax", existing_order.amount_tax),
        ):
            if key in values and currency.compare_amounts(values[key], current):
                return False
        if "to_invoice" in values and bool(values["to_invoice"]) != existing_order.to_invoice:
            return False
        if (
            values.get("timbro_document_code", existing_order.timbro_document_code)
            != existing_order.timbro_document_code
        ):
            return False
        if (
            values.get("fiscal_position_id")
            and int(values["fiscal_position_id"]) != existing_order.fiscal_position_id.id
        ):
            return False
        if values.get("partner_id") and int(values["partner_id"]) != existing_order.partner_id.id:
            return False

        if values.get("lines"):
            incoming = self._timbro_pos_line_input_signature(values["lines"])
            persisted = tuple(
                sorted(
                    (
                        line.product_id.id,
                        self._timbro_decimal_signature(line.qty),
                        self._timbro_decimal_signature(line.price_unit),
                        self._timbro_decimal_signature(line.discount or 0),
                        tuple(sorted(line.tax_ids.ids)),
                        line.refunded_orderline_id.id,
                    )
                    for line in existing_order.lines
                )
            )
            if incoming is None or incoming != persisted:
                return False
        if values.get("payment_ids"):
            incoming = self._timbro_pos_payment_input_signature(values["payment_ids"])
            persisted = tuple(
                sorted(
                    (
                        payment.payment_method_id.id,
                        self._timbro_decimal_signature(payment.amount),
                    )
                    for payment in existing_order.payment_ids
                )
            )
            if incoming is None or incoming != persisted:
                return False
        return True

    def process_saved_payments(self, order, existing_order):
        if existing_order.l10n_do_pos_fiscal_family == "e" and existing_order.is_singly_invoiced:
            currency = existing_order.currency_id
            if currency.compare_amounts(order.get("amount_total", 0.0), existing_order.amount_total) or (
                currency.compare_amounts(order.get("amount_paid", 0.0), existing_order.amount_paid)
            ):
                raise UserError(
                    self.env._("La factura de esta venta ya se emitió. Registra la propina en una venta nueva.")
                )
            return
        if existing_order.l10n_do_pos_fiscal_family == "e" and existing_order._timbro_pos_source_outbox():
            if not self._timbro_pos_replay_matches_source(order, existing_order):
                raise UserError(
                    self.env._(
                        "El comprobante fiscal de esta venta ya está retenido; registra el cambio en otra venta."
                    )
                )
            return
        super().process_saved_payments(order, existing_order)

    def action_pos_order_paid(self):
        direct_refunds_to_issue = self.browse()
        for order in self.filtered(lambda record: record.l10n_do_pos_fiscal_family == "e" and record.is_refund):
            if order._timbro_direct_refund_snapshot() is not None:
                direct_refunds_to_issue |= order
                if order.timbro_document_code != "34":
                    order.write({"timbro_document_code": "34"})
        self._timbro_validate_persisted_order()
        result = super().action_pos_order_paid()
        direct_sources = self.filtered(
            lambda order: (
                order.l10n_do_pos_fiscal_family == "e"
                and order.timbro_document_code == "32"
                and not order.to_invoice
                and not order.is_singly_invoiced
                and not order.is_refund
                and not order.payment_ids.filtered(lambda payment: payment.payment_method_id.type == "pay_later")
            )
        )
        direct_sources._timbro_enqueue_pos_issue()
        direct_refunds_to_issue._timbro_enqueue_pos_issue()
        return result

    def _l10n_do_pos_issue_fiscal_document(self):
        self.ensure_one()
        if self.l10n_do_pos_fiscal_family == "e":
            return True
        return super()._l10n_do_pos_issue_fiscal_document()

    def _timbro_refund_fiscal_lines(self):
        self.ensure_one()
        return self.lines.filtered("refunded_orderline_id")

    def _timbro_refund_correction_kind(self):
        """Cancel when this note exhausts the original fiscal quantities."""
        self.ensure_one()
        original = self.refunded_order_id
        if not original:
            return "correct_amounts"
        for line in original.lines:
            if line.product_uom_id.compare(line.refunded_qty, abs(line.qty)) != 0:
                return "correct_amounts"
        return "cancel"

    def _generate_pos_order_invoice(self):
        defer_fiscal_pdf = any(order.l10n_do_pos_fiscal_family == "e" for order in self)
        return super(
            PosOrder,
            self.with_context(
                l10n_do_timbro_internal_projection=False,
                l10n_do_timbro_hold_unreconciled_totals=True,
                generate_pdf=(False if defer_fiscal_pdf else self.env.context.get("generate_pdf", True)),
            ),
        )._generate_pos_order_invoice()

    def _prepare_invoice_vals(self):
        vals = super()._prepare_invoice_vals()
        if len(self) == 1 and self.l10n_do_pos_fiscal_family == "e":
            if self.is_refund:
                original = self.refunded_order_id
                direct_original_source = original._timbro_direct_e32_source_outbox() if original else False
                if direct_original_source:
                    direct_snapshot = self._timbro_direct_refund_snapshot()
                    direct_refund_source = self._timbro_pos_source_outbox()
                    if direct_snapshot and (
                        not direct_refund_source
                        or direct_refund_source.source_id != self.timbro_source_id
                        or direct_refund_source.source_version != self.timbro_source_version
                    ):
                        raise ValidationError(
                            self.env._("La devolución necesita conservar su única fuente E34 antes del crédito.")
                        )
                    if direct_refund_source and not direct_snapshot:
                        raise ValidationError(
                            self.env._("La fuente fiscal de esta devolución no corresponde a sus líneas POS.")
                        )
                    vals.update(
                        {
                            "l10n_latam_document_type_id": False,
                            "reversed_entry_id": (
                                original.account_move.id
                                if original.account_move and original.is_singly_invoiced
                                else False
                            ),
                            "timbro_pos_fiscal_origin_id": self.id,
                        }
                    )
                    return vals
                if (
                    not original
                    or not original.account_move
                    or original.account_move.timbro_operation_status not in {"accepted", "accepted_with_findings"}
                ):
                    raise ValidationError(
                        self.env._(
                            "La nota E34 solo puede prepararse desde una devolución POS enlazada "
                            "a una operación aceptada."
                        )
                    )
                fiscal_lines = self._timbro_refund_fiscal_lines()
                if fiscal_lines:
                    document_type = self.env["l10n_latam.document.type"]._timbro_for_code("34")
                    vals.update(
                        {
                            "l10n_latam_document_type_id": document_type.id,
                            "reversed_entry_id": original.account_move.id,
                            "timbro_adjustment_correction": self._timbro_refund_correction_kind(),
                            "timbro_adjustment_reason": self.pos_reference or self.name,
                        }
                    )
                else:
                    vals.update(
                        {
                            "l10n_latam_document_type_id": False,
                            "reversed_entry_id": original.account_move.id,
                        }
                    )
                return vals
            document_type = self.env["l10n_latam.document.type"]._timbro_for_code(self.timbro_document_code)
            vals["l10n_latam_document_type_id"] = document_type.id
            if self.timbro_document_code == "45":
                vals.update(
                    {
                        "timbro_government_entity_kind": self.timbro_government_entity_kind,
                        "timbro_government_authority_reference": self.timbro_government_authority_reference,
                    }
                )
            elif self.timbro_document_code == "44":
                vals.update(
                    {
                        "timbro_special_regime_basis_kind": self.timbro_special_regime_basis_kind,
                        "timbro_special_regime_authority_reference": self.timbro_special_regime_authority_reference,
                    }
                )
            elif self.timbro_document_code == "46":
                vals.update(
                    {
                        "timbro_exporter_kind": self.timbro_exporter_kind,
                        "timbro_export_authority_reference": self.timbro_export_authority_reference,
                    }
                )
        source_rows = (
            self.env["l10n_do_timbro.outbox"]
            .sudo()
            .search(
                [
                    ("pos_order_id", "in", self.ids),
                ]
            )
        )
        direct_source_order_ids = set(source_rows.mapped("pos_order_id").ids)
        direct_fiscal_sources = self.filtered(lambda order: order.id in direct_source_order_ids)
        if direct_fiscal_sources:
            if len(self) != 1 or len(direct_fiscal_sources) != 1:
                raise ValidationError(
                    self.env._("Una factura POS tardía solo puede conservar un origen fiscal directo.")
                )
            source_order = direct_fiscal_sources.ensure_one()
            if source_order.is_singly_invoiced:
                raise ValidationError(self.env._("Este pedido POS ya tiene una factura individual."))
            vals.update(
                {
                    "timbro_pos_fiscal_origin_id": source_order.id,
                    "l10n_latam_document_type_id": False,
                }
            )
        return vals
