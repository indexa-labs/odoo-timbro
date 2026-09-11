# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError

from .pos_config import ORDINARY_DOCUMENT_CODES


E32_ANONYMOUS_MAX_TOTAL = 250000


class PosOrder(models.Model):
    _inherit = "pos.order"

    @api.model
    def _load_pos_data_read(self, records, config):
        # `pos.order` intentionally leaves `_load_pos_data_fields` empty in
        # Community 19, which makes the generic loader retain the complete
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
            ("31", "E31 · Crédito fiscal"),
            ("32", "E32 · Consumo"),
            ("45", "E45 · Gubernamental"),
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
    timbro_fiscal_state = fields.Selection(
        selection=[
            ("commercial_paid", "Pagado comercialmente"),
            ("fiscal_pending", "Fiscal pendiente"),
            ("fiscal_issued", "Fiscal emitido"),
            ("action_required", "Requiere acción fiscal"),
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
    checkout_attempt_state = fields.Selection(related="checkout_attempt_id.state", store=True, readonly=True, copy=False)
    checkout_payment_status = fields.Char(related="checkout_attempt_id.payment_status", store=True, readonly=True, copy=False)
    checkout_payment_id = fields.Char(related="checkout_attempt_id.payment_id", store=True, readonly=True, copy=False)
    checkout_url = fields.Char(related="checkout_attempt_id.checkout_url", store=True, readonly=True, copy=False)
    checkout_locked = fields.Boolean(related="checkout_attempt_id.locked", store=True, readonly=True, copy=False)
    checkout_message = fields.Text(related="checkout_attempt_id.last_error_message", store=True, readonly=True, copy=False)

    @api.depends(
        "state", "config_id.timbro_enabled", "account_move",
        "account_move.timbro_operation_status", "account_move.timbro_fiscal_number",
    )
    def _compute_timbro_fiscal_state(self):
        for order in self:
            if order.state not in ("paid", "done"):
                order.timbro_fiscal_state = False
            elif not order.config_id.timbro_enabled:
                order.timbro_fiscal_state = "commercial_paid"
            elif not order.account_move:
                order.timbro_fiscal_state = "fiscal_pending"
            elif order.account_move.timbro_fiscal_number or order.account_move.timbro_operation_status in {
                "accepted", "accepted_with_findings"
            }:
                order.timbro_fiscal_state = "fiscal_issued"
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

    def _timbro_checkout_snapshot(self):
        """Build the immutable payable sale before any Checkout network call."""
        self.ensure_one()
        if not self.config_id.checkout_enabled:
            raise UserError(_("Checkout Timbro no está activado para esta configuración POS."))
        if not self.lines:
            raise UserError(_("Agregue al menos un producto antes de abrir Checkout."))
        items = []
        for line in self.lines.filtered(lambda candidate: not getattr(candidate, "timbro_checkout_tip", False)):
            base_taxes = line.tax_ids.filtered(lambda tax: getattr(tax, "timbro_tax_treatment", False))
            treatment = base_taxes[:1].timbro_tax_treatment if len(base_taxes) == 1 else None
            if not treatment:
                raise UserError(_("Cada línea necesita una clasificación fiscal Timbro explícita antes de cobrar."))
            legal_tip = any(getattr(tax, "timbro_additional_tax", "none") == "legal_tip" for tax in line.tax_ids)
            items.append({
                "id": str(line.id),
                "description": line.full_product_name or line.product_id.display_name,
                "quantity": format(line.qty, ".6f").rstrip("0").rstrip("."),
                "unit": "unit",
                "unit_price": format(line.price_unit, ".6f"),
                "item_kind": "service" if line.product_id.type == "service" else "good",
                "tax_kind": treatment,
                "tax_included": bool(any(tax.price_include for tax in base_taxes)),
                "legal_tip": legal_tip,
                "product": {"id": str(line.product_id.id), "name": line.product_id.display_name},
            })
        if not items:
            raise UserError(_("El pedido no tiene líneas cobrables para Checkout."))
        version = fields.Datetime.to_string(self.write_date or fields.Datetime.now())
        source = {"id": f"odoo-pos-order:{self.id}", "version": version}
        buyer = {"kind": "anonymous"}
        if self.partner_id and self.partner_id.vat:
            buyer = {
                "kind": "identified",
                "identity_kind": "foreign" if self.partner_id.country_id.code not in (False, "DO") else "domestic",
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
                "net": format(self.amount_tax and (self.amount_total - self.amount_tax) or self.amount_total, ".2f"),
                "tax": format(self.amount_tax, ".2f"),
                "legal_tip": "0.00",
                "non_billable": "0.00",
                "total": format(self.amount_total, ".2f"),
            },
            "document_type": self.timbro_document_code or self.config_id.timbro_default_document_code,
            "buyer": buyer,
            "government_entity_kind": self.timbro_government_entity_kind,
            "government_authority_reference": self.timbro_government_authority_reference,
            "service_label": self.config_id.name[:24],
            "table_identity": getattr(self, "table_id", False) and getattr(self.table_id, "id", False),
            "split_identity": getattr(self, "uuid", False),
        }

    def action_timbro_checkout_reserve(self):
        self.ensure_one()
        attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(self)
        return attempt._safe_projection()

    def action_timbro_checkout_process(self):
        self.ensure_one()
        attempt = self._timbro_checkout_active_attempt() or self.checkout_attempt_id
        if not attempt:
            attempt = self.env["pos_timbro.checkout_attempt"]._create_for_order(self)
        return attempt.action_process()

    def action_timbro_checkout_cancel(self):
        self.ensure_one()
        attempt = self._timbro_checkout_active_attempt() or self.checkout_attempt_id
        if not attempt:
            raise UserError(_("Este pedido no tiene un intento Checkout activo."))
        return attempt.action_cancel()

    def _timbro_checkout_apply_projection(self, attempt, normalized):
        self.ensure_one()
        fiscal = normalized.get("fiscalRecipient") or {}
        document_type = {"fiscal_credit": "31", "consumer": "32", "government": "45"}.get(fiscal.get("type"))
        if not document_type:
            raise UserError(_("Checkout devolvió un destinatario fiscal no admitido."))
        self._timbro_checkout_lock_order()
        if self.account_move:
            return
        buyer = fiscal.get("buyer") or {}
        buyer_tax_id = str(buyer.get("taxId") or "").replace("-", "").replace(" ", "")
        partner = self.partner_id
        if fiscal.get("type") == "consumer" and not buyer_tax_id:
            partner = self.config_id.timbro_anonymous_partner_id
        elif buyer_tax_id:
            partner = self.env["res.partner"].search([
                ("vat", "=", buyer_tax_id), "|", ("company_id", "=", False), ("company_id", "=", self.company_id.id),
            ], limit=1)
            if not partner:
                raise UserError(_("El comprador fiscal seleccionado en Checkout no existe en este POS."))
        if not partner or (partner.company_id and partner.company_id != self.company_id):
            raise UserError(_("Checkout no devolvió un comprador fiscal válido para esta empresa."))
        self.with_context(timbro_checkout_internal=True).write({
            "partner_id": partner.id,
            "timbro_document_code": document_type,
            "timbro_government_entity_kind": (fiscal.get("governmentEligibility") or {}).get("entityKind") or self.timbro_government_entity_kind,
            "timbro_government_authority_reference": (fiscal.get("governmentEligibility") or {}).get("authorityReference") or self.timbro_government_authority_reference,
        })
        tip = normalized.get("voluntaryTip", {}).get("minorUnits", 0)
        if tip and not self.config_id.checkout_tip_product_id:
            raise UserError(_("Checkout devolvió una propina pero no hay producto contable configurado."))
        if tip and not self.lines.filtered(lambda line: line.timbro_checkout_tip and line.timbro_checkout_tip_attempt_id == attempt.id):
            amount = tip / (10 ** self.currency_id.decimal_places)
            self.env["pos.order.line"].with_context(timbro_checkout_internal=True).create({
                "name": _("Propina voluntaria Checkout"),
                "full_product_name": _("Propina voluntaria Checkout"),
                "product_id": self.config_id.checkout_tip_product_id.id,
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
                self.env["pos_timbro.checkout_allocation"].create(vals)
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
    def _timbro_payment_values(self, order, session, config):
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
                continue
            if payment_method.type == "cash":
                continue
            if payment_method.type == "bank" and payment_method.payment_method_type == "terminal":
                continue
            raise UserError(_(
                "Timbro POS solo admite efectivo y terminales de pago. "
                "No se puede completar esta orden con %(method)s.",
                method=payment_method.display_name,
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
        self._timbro_payment_values(order, session, config)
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
        code = order.get("timbro_document_code") or config.timbro_default_document_code
        if code not in ORDINARY_DOCUMENT_CODES:
            raise ValidationError(_("El tipo de comprobante POS no está habilitado para este flujo."))
        if code in {"31", "45"} and not partner.vat:
            raise ValidationError(_("El tipo E%(code)s requiere seleccionar un cliente con RNC o cédula.", code=code))
        if code == "45" and not order.get("timbro_government_authority_reference"):
            raise ValidationError(_("El tipo E45 requiere la referencia de autoridad gubernamental antes de cobrar."))
        order["timbro_document_code"] = code
        order.setdefault("timbro_government_entity_kind", "central_government")
        order["to_invoice"] = True
        return order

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
                    continue
                if method.type != "cash" and not (
                    method.type == "bank" and method.payment_method_type == "terminal"
                ):
                    raise UserError(_(
                        "Timbro POS solo admite efectivo y terminales de pago."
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
            if order.timbro_document_code not in ORDINARY_DOCUMENT_CODES:
                raise ValidationError(_("La orden POS no tiene un tipo de comprobante ordinario válido."))
            if order.timbro_document_code in {"31", "45"} and not partner.vat:
                raise ValidationError(_(
                    "El tipo E%(code)s requiere un comprador identificado.",
                    code=order.timbro_document_code,
                ))
            if (
                order.timbro_document_code == "32"
                and not partner.vat
                and order.currency_id.compare_amounts(order.amount_total, E32_ANONYMOUS_MAX_TOTAL) > 0
            ):
                raise ValidationError(_(
                    "Una factura E32 superior a %(amount)s requiere RNC o cédula del comprador.",
                    amount=E32_ANONYMOUS_MAX_TOTAL,
                ))
            if order.timbro_document_code == "45" and not order.timbro_government_authority_reference:
                raise ValidationError(_(
                    "El tipo E45 requiere la referencia de autoridad gubernamental."
                ))
            order._timbro_validate_persisted_payment_methods()

    def write(self, vals):
        if not self.env.context.get("timbro_checkout_internal"):
            active = self.filtered(lambda record: record._timbro_checkout_active_attempt())
            fenced = {
                "lines", "payment_ids", "partner_id", "fiscal_position_id", "to_invoice",
                "timbro_document_code", "timbro_government_entity_kind", "timbro_government_authority_reference",
                "session_id", "config_id", "table_id", "preset_id", "uuid", "state",
            }
            if active and fenced.intersection(vals):
                raise UserError(_("La orden está bloqueada mientras Checkout tiene una autorización activa."))
        fiscal_identity_fields = {
            "partner_id", "fiscal_position_id", "to_invoice", "timbro_document_code",
            "timbro_government_entity_kind", "timbro_government_authority_reference",
        }
        if fiscal_identity_fields.intersection(vals):
            locked = self.filtered(lambda record: record.state != "draft")
            if locked:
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

    def action_pos_order_paid(self):
        self._timbro_validate_persisted_order()
        result = super().action_pos_order_paid()
        return result

    def _prepare_invoice_vals(self):
        vals = super()._prepare_invoice_vals()
        if len(self) == 1 and self.config_id.timbro_enabled:
            document_type = self.env["l10n_latam.document.type"].search([
                ("country_id.code", "=", "DO"),
                ("code", "=", self.timbro_document_code),
                ("internal_type", "=", "invoice"),
            ], limit=1)
            if not document_type:
                raise ValidationError(_(
                    "No existe el tipo de documento dominicano E%(code)s para esta empresa.",
                    code=self.timbro_document_code,
                ))
            vals["l10n_latam_document_type_id"] = document_type.id
            if self.timbro_document_code == "45":
                vals.update({
                    "timbro_government_entity_kind": self.timbro_government_entity_kind,
                    "timbro_government_authority_reference": self.timbro_government_authority_reference,
                })
        return vals

    def _get_invoice_lines_values(self, line_values, pos_line, move_type):
        values = super()._get_invoice_lines_values(line_values, pos_line, move_type)
        if pos_line.timbro_checkout_tip:
            values["timbro_checkout_tip"] = True
        return values

    def _get_invoice_post_context(self):
        context = super()._get_invoice_post_context()
        # Timbro owns the durable fiscal artifacts. POS must leave PDF delivery
        # to the connector/outbox and never download it from the payment callback.
        if self and all(self.mapped("config_id.timbro_enabled")):
            context["generate_pdf"] = False
        return context


class PosOrderLine(models.Model):
    _inherit = "pos.order.line"

    timbro_checkout_tip = fields.Boolean(string="Propina Checkout", readonly=True, copy=False)
    timbro_checkout_tip_attempt_id = fields.Many2one(
        "pos_timbro.checkout_attempt", string="Intento de propina Checkout", readonly=True, copy=False,
        ondelete="restrict",
    )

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

    def _timbro_snapshot(self):
        snapshot = super()._timbro_snapshot()
        for move in self:
            if move != self or not snapshot.get("lines"):
                continue
            tip_lines = move.invoice_line_ids.filtered(lambda line: line.timbro_checkout_tip)
            tip_ids = {line.id for line in tip_lines}
            if tip_ids:
                snapshot["lines"] = [line for line in snapshot["lines"] if line.get("source_line_id") not in tip_ids]
                for line in tip_lines:
                    computed = move._timbro_tax_totals(line)
                    snapshot["amount_untaxed"] -= computed["total_excluded"]
                    snapshot["amount_tax"] -= computed["total_included"] - computed["total_excluded"]
                    snapshot["amount_total"] -= computed["total_included"]
            allocations = move.pos_order_ids.mapped("checkout_attempt_id.allocation_ids")
            if allocations:
                snapshot["payment_allocations"] = [
                    {
                        "allocation_id": allocation.allocation_id,
                        "method": allocation.payment_method_summary or "other",
                        "amount": allocation.amount,
                    }
                    for allocation in allocations
                ]
        return snapshot
