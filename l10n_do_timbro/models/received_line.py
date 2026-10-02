# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from decimal import Decimal

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

_INTERNAL = "l10n_do_timbro_received_internal"


class TimbroReceivedDocumentLine(models.Model):
    _name = "l10n_do_timbro.received_document_line"
    _description = "Línea de comprobante recibido"
    _order = "line_number, id"
    _check_company_auto = True

    received_document_id = fields.Many2one(
        "l10n_do_timbro.received_document", string="Comprobante recibido", required=True, ondelete="cascade", index=True
    )
    company_id = fields.Many2one(related="received_document_id.company_id", store=True, index=True)
    currency_id = fields.Many2one("res.currency", string="Moneda", required=True, readonly=True)
    line_number = fields.Integer(string="Línea", required=True, readonly=True)
    item_code = fields.Char(string="Código", readonly=True)
    item_codes = fields.Json(readonly=True, copy=False, exportable=False, default=list)
    item_name = fields.Char(string="Artículo", required=True, readonly=True)
    description = fields.Text(string="Descripción", readonly=True)
    quantity_text = fields.Char(string="Cantidad firmada", readonly=True)
    quantity = fields.Float(string="Cantidad", digits=(16, 4), readonly=True)
    measurement_unit_code = fields.Char(string="Código de unidad", readonly=True)
    unit_price_text = fields.Char(string="Precio unitario firmado", readonly=True)
    unit_price = fields.Monetary(string="Precio unitario", currency_field="currency_id", readonly=True)
    discount_text = fields.Char(string="Descuento", readonly=True)
    surcharge_text = fields.Char(string="Recargo", readonly=True)
    billing_indicator = fields.Selection(
        [("1", "ITBIS 18%"), ("2", "ITBIS 16%"), ("3", "ITBIS 0%"), ("4", "Exento"), ("5", "No facturable")],
        string="Tipo de facturación",
        required=True,
        readonly=True,
    )
    good_or_service = fields.Selection([("1", "Bien"), ("2", "Servicio")], string="Bien o servicio", readonly=True)
    amount_text = fields.Char(string="Monto firmado", readonly=True)
    amount = fields.Monetary(string="Monto", currency_field="currency_id", readonly=True)
    unit_price_dop_text = fields.Char(string="Precio unitario en DOP", readonly=True)
    discount_dop_text = fields.Char(string="Descuento en DOP", readonly=True)
    surcharge_dop_text = fields.Char(string="Recargo en DOP", readonly=True)
    amount_dop_text = fields.Char(string="Monto en DOP", readonly=True)
    additional_tax_codes = fields.Char(string="Códigos de impuestos adicionales", readonly=True)
    vendor_bill_line_ids = fields.One2many(
        "account.move.line",
        "timbro_received_document_line_id",
        string="Líneas de factura de proveedor",
        readonly=True,
    )
    itbis_withheld_text = fields.Char(string="ITBIS retenido", readonly=True)
    isr_withheld_text = fields.Char(string="ISR retenido", readonly=True)
    include_in_bill = fields.Boolean(string="Incluir en la factura", default=True)
    product_id = fields.Many2one(
        "product.product",
        string="Producto",
        domain="['|', ('company_id', '=', False), ('company_id', '=', company_id)]",
        check_company=True,
    )
    account_id = fields.Many2one(
        "account.account",
        string="Cuenta de gasto",
        check_company=True,
        domain="[('account_type', 'in', ('expense', 'expense_depreciation', 'expense_direct_cost')), "
        "('company_ids', 'in', company_id)]",
    )
    tax_ids = fields.Many2many(
        "account.tax",
        string="Impuestos",
        check_company=True,
        domain="[('type_tax_use', '=', 'purchase'), ('company_id', '=', company_id)]",
    )
    product_uom_id = fields.Many2one(
        "uom.uom",
        string="Unidad de medida",
    )
    mapping_state = fields.Selection(
        [("needs_mapping", "Falta cuenta o impuestos"), ("ready", "Listo")],
        string="Lista para la factura",
        compute="_compute_mapping_state",
    )

    _source_fields = {
        "received_document_id",
        "currency_id",
        "line_number",
        "item_code",
        "item_codes",
        "item_name",
        "description",
        "quantity_text",
        "quantity",
        "measurement_unit_code",
        "unit_price_text",
        "unit_price",
        "discount_text",
        "surcharge_text",
        "billing_indicator",
        "good_or_service",
        "amount_text",
        "amount",
        "unit_price_dop_text",
        "discount_dop_text",
        "surcharge_dop_text",
        "amount_dop_text",
        "additional_tax_codes",
        "itbis_withheld_text",
        "isr_withheld_text",
    }

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su or not self.env.context.get(_INTERNAL):
            raise AccessError(self.env._("Las líneas de los comprobantes recibidos llegan solo desde Timbro."))
        self.env["ir.module.module"]._timbro_lock_installed_modules("l10n_do_timbro")
        return super().create(vals_list)

    @api.depends(
        "include_in_bill",
        "account_id",
        "tax_ids",
        "billing_indicator",
        "product_id",
        "product_uom_id",
        "product_uom_id.timbro_dgii_unit_code",
        "measurement_unit_code",
        "received_document_id.tax_included",
    )
    def _compute_mapping_state(self):
        for line in self:
            if not line.include_in_bill:
                line.mapping_state = "ready"
                continue
            treatment = {"1": "itbis_18", "2": "itbis_16", "3": "zero_rated", "4": "exempt"}.get(line.billing_indicator)
            base_taxes = line.tax_ids.filtered("l10n_do_fiscal_tax_treatment")
            tax_matches = treatment == "exempt" and not base_taxes
            if treatment != "exempt":
                tax_matches = len(base_taxes) == 1 and base_taxes.l10n_do_fiscal_tax_treatment == treatment
            inclusion_matches = all(tax.price_include == line.received_document_id.tax_included for tax in base_taxes)
            expected_uom_code = line.measurement_unit_code or "43"
            uom_matches = line.product_uom_id.timbro_dgii_unit_code == expected_uom_code and (
                not line.product_id or line.product_uom_id._has_common_reference(line.product_id.uom_id)
            )
            line.mapping_state = (
                "ready" if line.account_id and tax_matches and inclusion_matches and uom_matches else "needs_mapping"
            )

    @api.constrains("product_id", "account_id", "tax_ids", "received_document_id")
    def _check_mapping_company(self):
        for line in self:
            company = line.company_id
            if line.product_id.company_id and line.product_id.company_id != company:
                raise ValidationError(self.env._("El producto elegido es de otro negocio."))
            if line.account_id and company not in line.account_id.company_ids:
                raise ValidationError(self.env._("La cuenta de gasto elegida no está disponible en este negocio."))
            if any(tax.company_id != company for tax in line.tax_ids):
                raise ValidationError(self.env._("Los impuestos de compra elegidos deben ser de este negocio."))
            if (
                line.product_id
                and line.product_uom_id
                and not line.product_uom_id._has_common_reference(line.product_id.uom_id)
            ):
                raise ValidationError(self.env._("La unidad elegida debe ser compatible con la del producto."))

    def write(self, values):
        if self._source_fields.intersection(values) and (not self.env.su or not self.env.context.get(_INTERNAL)):
            raise AccessError(self.env._("Los datos de la línea recibida los actualiza solo la conexión con Timbro."))
        if {"product_id", "account_id", "tax_ids", "product_uom_id", "include_in_bill"}.intersection(values):
            if any(line.received_document_id.vendor_bill_id for line in self):
                raise UserError(self.env._("Las líneas no se pueden cambiar después de crear la factura de proveedor."))
        return super().write(values)

    def _supplier_product_candidates(self):
        self.ensure_one()
        document = self.received_document_id
        company = document.company_id
        supplier = document.partner_id.commercial_partner_id
        item_codes = self.item_codes or []
        codes = [
            item_code["code"]
            for item_code in item_codes
            if isinstance(item_code, dict) and isinstance(item_code.get("code"), str) and item_code["code"].strip()
        ]
        if not company or not supplier or not codes or not document.issued_on:
            return self.env["product.product"]

        supplier_infos = (
            self.env["product.supplierinfo"]
            .with_company(company)
            .search(
                [
                    ("partner_id.commercial_partner_id", "=", supplier.id),
                    ("partner_id.active", "=", True),
                    ("product_code", "in", list(dict.fromkeys(codes))),
                    ("company_id", "in", [False, company.id]),
                    "|",
                    ("date_start", "=", False),
                    ("date_start", "<=", document.issued_on),
                    "|",
                    ("date_end", "=", False),
                    ("date_end", ">=", document.issued_on),
                ]
            )
        )
        products = self.env["product.product"]
        for supplier_info in supplier_infos:
            if supplier_info.product_id:
                products |= supplier_info.product_id
            else:
                products |= supplier_info.product_tmpl_id.product_variant_ids
        return products.filtered(
            lambda product: product.active and (not product.company_id or product.company_id == company)
        )

    def _auto_match(self):
        for line in self:
            scoped_line = line.with_company(line.company_id)
            product = scoped_line.env["product.product"]
            if scoped_line.item_codes:
                candidates = scoped_line._supplier_product_candidates()
                if len(candidates) == 1:
                    product = candidates
            account = product.property_account_expense_id or product.categ_id.property_account_expense_categ_id
            treatment = {"1": "itbis_18", "2": "itbis_16", "3": "zero_rated"}.get(scoped_line.billing_indicator)
            taxes = scoped_line.env["account.tax"]
            if treatment:
                candidates = scoped_line.env["account.tax"].search(
                    [
                        ("company_id", "=", scoped_line.company_id.id),
                        ("type_tax_use", "=", "purchase"),
                        ("l10n_do_fiscal_tax_treatment", "=", treatment),
                        ("price_include", "=", scoped_line.received_document_id.tax_included),
                    ],
                    limit=2,
                )
                if len(candidates) == 1:
                    taxes = candidates
            expected_uom_code = scoped_line.measurement_unit_code or "43"
            product_uom = product.uom_id if product else scoped_line.env["uom.uom"]
            if not product_uom or product_uom.timbro_dgii_unit_code != expected_uom_code:
                candidates = scoped_line.env["uom.uom"].search(
                    [
                        ("timbro_dgii_unit_code", "=", expected_uom_code),
                    ],
                    limit=2,
                )
                product_uom = candidates if len(candidates) == 1 else scoped_line.env["uom.uom"]
            values = {}
            if product:
                values["product_id"] = product.id
            if account:
                values["account_id"] = account.id
            if taxes:
                values["tax_ids"] = [Command.set(taxes.ids)]
            if product_uom:
                values["product_uom_id"] = product_uom.id
            if values:
                scoped_line.write(values)

    def _bill_line_values(self):
        self.ensure_one()
        gross = Decimal(self.unit_price_text) * Decimal(self.quantity_text)
        discount = Decimal(self.discount_text)
        surcharge = Decimal(self.surcharge_text)
        discount_percent = Decimal("0") if gross == 0 else (discount - surcharge) * Decimal("100") / gross
        return {
            "sequence": self.line_number,
            "product_id": self.product_id.id or False,
            "name": self.description or self.item_name,
            "account_id": self.account_id.id,
            "quantity": self.quantity,
            "product_uom_id": self.product_uom_id.id,
            "price_unit": self.unit_price,
            "discount": float(discount_percent),
            "tax_ids": [Command.set(self.tax_ids.ids)],
        }
