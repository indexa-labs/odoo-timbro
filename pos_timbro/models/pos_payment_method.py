# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models
from odoo.addons.payment_timbro.utils import (
    timbro_amount,
    timbro_decimal,
    timbro_money,
    timbro_tax_is_itbis,
    timbro_zero_refund_tax,
)
from odoo.exceptions import AccessError, UserError, ValidationError
from timbro_sdk import TimbroError

from .checkout_client import (
    CHECKOUT_EXPIRES_AFTER_SECONDS,
    checkout_payment_reference,
    checkout_refund_reference,
    describe_error,
)


class PosPaymentMethod(models.Model):
    _inherit = "pos.payment.method"

    def _get_external_qr_provider_selection(self):
        return [*super()._get_external_qr_provider_selection(), ("timbro", "Timbro Checkout")]

    @api.model_create_multi
    def create(self, vals_list):
        values_list = [dict(values) for values in vals_list]
        for values in values_list:
            company = self.env["res.company"].browse(
                values.get("company_id") or self.env.context.get("default_company_id") or self.env.company.id
            )
            provider = values.get("payment_provider", self.env.context.get("default_payment_provider"))
            explicit_journal_id = values.get("journal_id") or self.env.context.get("default_journal_id")
            if provider == "timbro":
                # point_of_sale's create() defaults a bank method's outstanding account from these values alone,
                # with the current company, before context defaults apply.
                values.setdefault("company_id", company.id)
                if not values.get("outstanding_account_id") and "default_outstanding_account_id" in self.env.context:
                    values["outstanding_account_id"] = self.env.context["default_outstanding_account_id"]
                payment_provider = self._timbro_checkout_provider(company)
                if payment_provider and payment_provider.journal_id and not explicit_journal_id:
                    values["journal_id"] = payment_provider.journal_id.id
                if (
                    payment_provider
                    and payment_provider.journal_id
                    and (values.get("journal_id") or self.env.context.get("default_journal_id"))
                    == payment_provider.journal_id.id
                    and not values.get("outstanding_account_id")
                    and "default_outstanding_account_id" not in self.env.context
                ):
                    account = self._timbro_provider_outstanding_account(payment_provider)
                    if account:
                        values["outstanding_account_id"] = account.id
        return super().create(values_list)

    @api.onchange("payment_provider", "company_id")
    def _onchange_timbro_default_card_journal(self):
        for method in self:
            if (
                method.payment_provider == "timbro"
                and not method.journal_id
                and not self.env.context.get("default_journal_id")
            ):
                provider = method._timbro_checkout_provider(method.company_id)
                if provider and provider.journal_id:
                    method.journal_id = provider.journal_id

    @api.onchange("journal_id")
    def _onchange_journal_id(self):
        result = super()._onchange_journal_id()
        for method in self.filtered(lambda method: method.payment_provider == "timbro" and method.journal_id):
            provider = method._timbro_checkout_provider(method.company_id)
            if provider and method.journal_id == provider.journal_id:
                if "default_outstanding_account_id" in self.env.context:
                    method.outstanding_account_id = self.env.context["default_outstanding_account_id"]
                elif account := method._timbro_provider_outstanding_account(provider):
                    method.outstanding_account_id = account
        return result

    def _timbro_checkout_provider(self, company):
        if not company:
            return self.env["payment.provider"]
        return (
            self.env["payment.provider"]
            .with_company(company)
            .search([("code", "=", "timbro"), ("company_id", "=", company.id)], limit=1)
        )

    def _timbro_provider_outstanding_account(self, provider):
        line = provider.journal_id.inbound_payment_method_line_ids.filtered(
            lambda method_line: method_line.payment_provider_id == provider
        )[:1]
        return line.payment_account_id

    def create_timbro_payment(self, session_id, payment_uuid, send_key, amount, tax_included):
        """Create the Checkout payment for one send of a POS payment line; repeating it returns the same payment.

        `tax_included` is the ITBIS inside `amount`; Checkout requires it on an amount-only payment.
        """
        self._timbro_checkout_check_access()
        session = self.env["pos.session"].browse(session_id if isinstance(session_id, int) else []).exists()
        if (
            not isinstance(send_key, int)
            or send_key < 1
            or session.state not in ("opening_control", "opened")
            or self not in session.config_id.payment_method_ids
        ):
            raise UserError(self.env._("The Checkout payment attempt is not valid."))
        if not self.company_id._timbro_collects_payments():
            raise UserError(
                self.env._(
                    "Timbro does not let this company collect payments yet. Ask your Odoo administrator to check "
                    "Timbro Checkout in Invoicing › Configuration › Online Payments."
                )
            )
        currency = self.company_id.currency_id
        request = {
            "reference": checkout_payment_reference(session.id, payment_uuid, send_key),
            "sale": {
                "kind": "amount",
                "amount": timbro_money(currency, amount),
                "tax": {"includedAmount": timbro_amount(currency, tax_included)},
                "description": self.name,
            },
            "expiresAfterSeconds": CHECKOUT_EXPIRES_AFTER_SECONDS,
            "checkoutPreferences": {"splits": False, "tips": False},
        }
        return self._timbro_payment_projection(self._timbro_checkout(lambda client: client.payments.create(request)))

    def get_timbro_payment(self, payment_id):
        self._timbro_checkout_check_access()
        return self._timbro_payment_projection(self._timbro_checkout_payment(payment_id))

    def cancel_timbro_payment(self, payment_id):
        self._timbro_checkout_check_access()
        return self._timbro_payment_projection(self._timbro_checkout(lambda client: client.payments.cancel(payment_id)))

    def create_timbro_refund(self, order_uuid, payment_uuid):
        """Refund the Checkout refund line `payment_uuid` of the draft return `order_uuid` the register synced.

        Checkout moves money the moment it accepts a refund, so the server takes the amount and the refunded payment
        from the return it holds, never from the browser. The refund belongs to its line, so repeating the call
        returns the same refund; another attempt needs a new line.
        """
        self._timbro_checkout_check_access()
        currency = self.company_id.currency_id
        order = self.env["pos.order"].search(
            [
                ("uuid", "=", order_uuid if isinstance(order_uuid, str) else False),
                ("state", "=", "draft"),
                ("company_id", "=", self.company_id.id),
                ("session_id.state", "in", ("opening_control", "opened")),
                ("config_id.payment_method_ids", "in", self.ids),
            ],
            limit=1,
        )
        line = order.payment_ids.filtered_domain(
            [
                ("uuid", "=", payment_uuid if isinstance(payment_uuid, str) else False),
                ("payment_method_id", "=", self.id),
            ]
        )
        amount = -line.amount
        refunds = order.payment_ids.filtered_domain([("payment_method_id", "=", self.id), ("amount", "<", 0)])
        refunded = order.refunded_order_id.payment_ids.filtered_domain(
            [
                ("payment_method_id.payment_provider", "=", "timbro"),
                ("transaction_id", "!=", False),
                ("amount", ">=", amount),
            ]
        )[:1]
        if not line or currency.compare_amounts(amount, 0) <= 0 or not refunded:
            raise UserError(
                self.env._("Only the return of a sale paid with Timbro Checkout can be refunded with Checkout.")
            )
        if currency.compare_amounts(-sum(refunds.mapped("amount")), -order.amount_total) > 0:
            raise UserError(self.env._("A Checkout refund cannot be more than the return gives back."))
        request = {
            "paymentId": refunded.transaction_id,
            "refundReference": checkout_refund_reference(payment_uuid),
            "amount": timbro_money(currency, amount),
        }
        if currency.compare_amounts(amount, refunded.amount) < 0:
            refund_amount = timbro_decimal(currency, amount)
            order_total = timbro_decimal(currency, -order.amount_total)
            order_tax = timbro_decimal(currency, -order.amount_tax)
            zero = timbro_decimal(currency, 0)
            if order_tax == zero:
                request["taxAmount"] = timbro_money(currency, zero)
            elif refund_amount == order_total:
                return_itbis = self._timbro_return_order_itbis(order, currency)
                if return_itbis is None:
                    raise ValidationError(
                        self.env._(
                            "Timbro needs the exact ITBIS for this partial refund. Classify every tax on the "
                            "return order so its exact ITBIS can be determined."
                        )
                    )
                request["taxAmount"] = timbro_money(currency, return_itbis)
            else:

                def _create_refund(client):
                    zero_tax = timbro_zero_refund_tax(client, currency, refunded.transaction_id)
                    if zero_tax is None:
                        raise ValidationError(
                            self.env._(
                                "Timbro needs the exact ITBIS for this partial refund. Match the refund amount to "
                                "the return order total."
                            )
                        )
                    request["taxAmount"] = timbro_money(currency, zero_tax)
                    return client.refunds.create(request)

                return self._timbro_refund_projection(self._timbro_checkout(_create_refund))
        return self._timbro_refund_projection(self._timbro_checkout(lambda client: client.refunds.create(request)))

    def _timbro_return_order_itbis(self, order, currency):
        """Return exact ITBIS on a POS return order from classified line taxes, or None if unprovable."""
        zero = timbro_decimal(currency, 0)
        lines = getattr(order, "lines", None)
        if lines is None:
            return timbro_decimal(currency, -order.amount_tax)
        if not lines:
            return zero if timbro_decimal(currency, -order.amount_tax) == zero else None
        itbis = zero
        for line in lines:
            taxes = getattr(line, "tax_ids_after_fiscal_position", None)
            if taxes is None:
                taxes = getattr(line, "tax_ids", ())
            if not taxes:
                continue
            flat_taxes = taxes.flatten_taxes_hierarchy() if hasattr(taxes, "flatten_taxes_hierarchy") else taxes
            tax_by_id = {}
            for tax in flat_taxes:
                is_itbis = timbro_tax_is_itbis(tax)
                if is_itbis is None:
                    return None
                tax_by_id[tax.id] = is_itbis
            unit_price = line.price_unit * (1 - (getattr(line, "discount", 0.0) or 0.0) / 100.0)
            computed = taxes.compute_all(
                unit_price,
                currency,
                -line.qty,
                product=getattr(line, "product_id", None),
                partner=getattr(order, "partner_id", None),
            )
            for tax_data in computed.get("taxes", ()):
                if tax_by_id.get(tax_data["id"]):
                    itbis += timbro_decimal(currency, tax_data["amount"])
        return itbis if itbis >= zero else None

    def get_timbro_refund(self, refund_id):
        self._timbro_checkout_check_access()
        return self._timbro_refund_projection(self._timbro_checkout_refund(refund_id))

    def _timbro_checkout_check_access(self):
        self.ensure_one()
        self.check_access("read")
        if self.payment_provider != "timbro" or not self.env.user.has_group("point_of_sale.group_pos_user"):
            raise AccessError(self.env._("This payment method does not charge with Timbro Checkout."))

    def _timbro_checkout_payment(self, payment_id):
        """Return Checkout's current Payment, read with the company key."""
        return self._timbro_checkout(lambda client: client.payments.retrieve(payment_id))

    def _timbro_checkout_refund(self, refund_id):
        """Return Checkout's current Refund, read with the company key."""
        return self._timbro_checkout(lambda client: client.refunds.retrieve(refund_id))

    def _timbro_checkout(self, operation):
        """Run `operation` on the company's Payments client; an SDK error becomes the register's message."""
        self.ensure_one()
        try:
            with self.company_id._timbro_checkout_client() as client:
                return operation(client)
        except TimbroError as error:
            message, action = describe_error(error, self.env)
            raise UserError(self.env._("%(message)s %(action)s", message=message, action=action)) from error

    @api.model
    def _timbro_payment_projection(self, payment):
        # A declined attempt keeps the Payment open: `lastDecline` is the newest one, until the payer submits again.
        projection = {
            "id": payment["id"],
            "status": payment["status"],
            "url": (payment.get("nextAction") or {}).get("url"),
            "lastDecline": payment.get("lastDecline"),
        }
        if payment.get("hold") is not None:
            projection["hold"] = payment["hold"]
        if payment.get("split") is not None:
            projection["split"] = payment["split"]
        return projection

    @api.model
    def _timbro_refund_projection(self, refund):
        return {"id": refund["id"], "status": refund["status"], "decline": (refund.get("decline") or {}).get("message")}
