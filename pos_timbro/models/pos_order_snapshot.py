# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import json
from decimal import Decimal

from odoo import fields, models
from odoo.addons.l10n_do_fiscal.models.account_tax import DO_BASE_TAX_CLASSIFICATIONS
from odoo.addons.l10n_do_timbro.mapping import (
    MappingError,
    build_issue_request,
    check_fiscal_totals,
    discounted_unit_price,
)
from odoo.exceptions import UserError, ValidationError

from .payment_projection import (
    PaymentProjectionError,
    reconciled_fiscal_payment_allocations,
)


class PosOrder(models.Model):
    _inherit = "pos.order"

    def _timbro_pos_line_snapshot(self, line):
        if line.qty <= 0:
            raise MappingError(
                "invalid_quantity",
                self.env._("A POS line quantity must be greater than zero"),
                self.env._("Fix the quantity and try again."),
            )
        if line.discount < 0 or line.discount > 100:
            raise MappingError(
                "discount_invalid",
                self.env._("A POS line discount must be between 0% and 100%"),
                self.env._("Fix the discount and try again."),
            )

        taxes = line.tax_ids_after_fiscal_position
        additional_taxes = taxes.filtered(
            lambda tax: tax.l10n_do_tax_classification in {"legal_tip", "special_regime_additional"}
        )
        legal_taxes = additional_taxes.filtered(lambda tax: tax.l10n_do_tax_classification == "legal_tip")
        if additional_taxes - legal_taxes:
            raise MappingError(
                "additional_tax_unsupported",
                self.env._("E44 additional codes are not supported on this E32 sale"),
                self.env._("Remove the line's additional code and try again."),
            )
        if len(legal_taxes) > 1:
            raise MappingError(
                "additional_tax_unsupported",
                self.env._("A POS line supports only one additional legal tip"),
                self.env._("Keep a single legal tip per line or remove the additional tax."),
            )
        base_taxes = taxes - additional_taxes
        treatments = base_taxes.mapped("l10n_do_tax_classification")
        treatment = treatments[0] if len(treatments) == 1 and treatments[0] in DO_BASE_TAX_CLASSIFICATIONS else None
        if not base_taxes or not treatment:
            raise MappingError(
                "tax_treatment_missing",
                self.env._(
                    "The line “%(name)s” needs a tax with a DGII classification",
                    name=line.full_product_name or line.product_id.display_name,
                ),
                self.env._("Set a tax with a DGII classification on the line and try again."),
            )

        legal_tip = bool(legal_taxes)
        if legal_tip:
            legal_tax = legal_taxes[0]
            if self.currency_id.name != "DOP":
                raise MappingError(
                    "legal_tip_foreign_currency",
                    self.env._("The legal tip is only supported on sales in Dominican pesos"),
                    self.env._("Use DOP or remove the legal tip and try again."),
                )
            if len(base_taxes) != 1 or treatment not in {"itbis_18", "itbis_16", "zero_rated", "exempt"}:
                raise MappingError(
                    "legal_tip_base_unsupported",
                    self.env._("The legal tip needs a line with a single supported base tax"),
                    self.env._("Use ITBIS 18%, ITBIS 16%, zero-rated, or exempt together with the legal tip."),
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
                    self.env._("The legal tip must be a 10% sales tax that is not included in the price"),
                    self.env._("Set the legal tip as a 10% tax that is not included in the price or in the base."),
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
                self.env._("A non-billable line cannot carry taxes"),
                self.env._("Use a zero-rated tax on that line."),
            )

        description = line.full_product_name or line.product_id.display_name
        unit_price, exact_price = discounted_unit_price(line.price_unit, line.discount)
        return {
            "source_line_id": line.uuid or line.id,
            "description": description,
            "item_kind": "service" if line.product_id.type == "service" else "good",
            "measurement_unit": line.product_uom_id.l10n_do_unit_code,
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
        if self.l10n_do_document_code != "32" or self.is_refund:
            raise MappingError(
                "pos_source_unsupported",
                self.env._("Direct issuance from the POS only supports ordinary E32 sales"),
                self.env._("Use the sale's invoice for the other document types."),
            )
        if self.state not in {"paid", "done"} or self.is_singly_invoiced:
            raise MappingError(
                "pos_source_state_invalid",
                self.env._("The POS sale must be paid and have no invoice"),
                self.env._("Confirm the sale's payment or use its invoice as the fiscal source."),
            )
        if not self.lines:
            raise MappingError(
                "empty_invoice",
                self.env._("The E32 document needs at least one line"),
                self.env._("Add a line and try again."),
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
                    self.env._("Timbro requires the company's currency to be DOP"),
                    self.env._("Change the company's currency to DOP and try again."),
                )
            exchange_rate = currency._get_conversion_rate(
                currency,
                self.company_id.currency_id,
                self.company_id,
                fields.Date.to_date(self.date_order) or fields.Date.context_today(self),
            )

        payment_entries = [
            {
                "method": payment.payment_method_id.l10n_do_payment_form,
                "amount": payment.amount,
            }
            for payment in self.payment_ids.filtered("amount")
        ]
        try:
            payment_allocations = reconciled_fiscal_payment_allocations(payment_entries, amount_total)
        except PaymentProjectionError as error:
            raise UserError(
                self.env._(
                    "The order's payments cannot be shown in the fiscal payment table: %(error)s",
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
            "payment_type": "3" if currency.is_zero(self.amount_total) else "1",
            "payment_allocations": payment_allocations,
            "lines": fiscal_lines,
        }

    def _timbro_pos_issue_request(self, *, reconcile_totals=True):
        self.ensure_one()
        if self.is_refund:
            snapshot = self._timbro_direct_refund_snapshot()
            if snapshot is None:
                raise UserError(self.env._("This return has no fiscal lines to issue a POS E34 note."))
        else:
            snapshot = self._timbro_pos_snapshot()
        if reconcile_totals:
            check_fiscal_totals(snapshot)
        return build_issue_request(snapshot)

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
                self.env._("The E34 return must keep the company, customer, and POS configuration of its E32 sale.")
            )
        try:
            original_request = json.loads(original_outbox.payload_json)
            if not isinstance(original_request, dict):
                raise TypeError("The retained Invoice request is not an object")
            original_items = original_request.get("items")
            if not isinstance(original_items, list):
                raise TypeError("The retained Invoice items are not a list")
        except (TypeError, ValueError, KeyError) as error:
            raise ValidationError(self.env._("The original sale does not keep its signed fiscal lines.")) from error
        wire_buyer = original_request.get("buyer") or {}
        identity_kind = wire_buyer.get("kind", "anonymous")
        if identity_kind not in {"anonymous", "domestic"}:
            raise ValidationError(self.env._("An E34 return for a foreign identity is not supported in the POS."))
        buyer = {"identity_kind": identity_kind}
        if identity_kind == "domestic":
            buyer.update({"tax_id": wire_buyer.get("taxId"), "legal_name": wire_buyer.get("legalName")})

        originals_by_id = {}
        for source_item in original_items:
            if not isinstance(source_item, dict):
                raise ValidationError(
                    self.env._("The fiscal lines of the original sale do not have unique references.")
                )
            source_id = source_item.get("id")
            if not isinstance(source_id, str) or source_id in originals_by_id:
                raise ValidationError(
                    self.env._("The fiscal lines of the original sale do not have unique references.")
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
                raise ValidationError(self.env._("Each return line must keep its original product, price, and taxes."))
            source_id = original_line.uuid or str(original_line.id)
            source_item = originals_by_id.get(str(source_id))
            if not source_item or source_item.get("kind") not in {"good", "service"}:
                raise ValidationError(self.env._("Each return line must match a line of the E32 sale."))
            source_tax = source_item.get("tax") or {}
            treatment = source_tax.get("kind")
            if treatment not in {"itbis_18", "itbis_16", "zero_rated", "exempt", "non_billable"}:
                treatment = None
            if not treatment:
                raise ValidationError(
                    self.env._("The original sale has a line classification that is not compatible with E34.")
                )
            quantity = Decimal(str(abs(line.qty)))
            source_quantity = Decimal(str(source_item.get("quantity") or "0"))
            returned_quantity = returned_quantity_by_source.get(str(source_item["id"]), Decimal("0"))
            returned_quantity += quantity
            returned_quantity_by_source[str(source_item["id"])] = returned_quantity
            if quantity <= 0 or returned_quantity > source_quantity:
                raise ValidationError(self.env._("The returned quantity cannot exceed the original fiscal quantity."))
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
            "affected_invoice_id": original.timbro_invoice_id,
            "original_source_id": original_outbox.source_id,
            "original_source_version": original_outbox.source_version,
            "affected_document_type": "32",
            "adjustment_correction": "correct_amounts",
            "adjustment_reason": self.name or self.pos_reference,
            "lines": source_lines,
        }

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
