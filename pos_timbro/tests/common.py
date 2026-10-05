"""Shared setup for Timbro POS browser tours."""

from odoo.addons.l10n_do_timbro.tests.common import connect_timbro
from odoo.addons.point_of_sale.tests.test_frontend import TestPointOfSaleHttpCommon

from .payments import set_payments_key


class TimbroPosTourCommon(TestPointOfSaleHttpCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.main_pos_config.company_id
        company.country_id = cls.env.ref("base.do")
        company.account_fiscal_country_id = cls.env.ref("base.do")
        dop = cls.env.ref("base.DOP")
        dop.active = True
        company.currency_id = dop
        set_payments_key(company)
        tax_group = cls.env["account.tax.group"].create(
            {
                "name": "POS Timbro ITBIS",
                "company_id": company.id,
                "country_id": company.country_id.id,
            }
        )
        tax = cls.env["account.tax"].create(
            {
                "name": "POS Timbro ITBIS 18",
                "amount": 18,
                "amount_type": "percent",
                "type_tax_use": "sale",
                "company_id": company.id,
                "tax_group_id": tax_group.id,
                "l10n_do_fiscal_tax_treatment": "itbis_18",
            }
        )
        cls.anonymous = cls.env["res.partner"].create(
            {
                "name": "Consumidor POS sin RNC",
                "company_id": company.id,
            }
        )
        company.timbro_final_consumer_partner_id = cls.anonymous
        cls.rnc_customer = cls.env["res.partner"].create(
            {
                "name": "Cliente Crédito Fiscal",
                "vat": "101850043",
                "country_id": company.country_id.id,
            }
        )
        pricelist = cls.env["product.pricelist"].create(
            {
                "name": "Timbro POS DOP",
                "currency_id": dop.id,
            }
        )
        cls.main_pos_config.write(
            {
                "pricelist_id": pricelist.id,
                "available_pricelist_ids": [(6, 0, pricelist.ids)],
            }
        )
        cls.env["product.product"].create(
            [
                {
                    "name": "Timbro POS good",
                    "available_in_pos": True,
                    "list_price": 100,
                    "company_id": company.id,
                    "taxes_id": [(6, 0, tax.ids)],
                },
                {
                    "name": "Timbro POS premium",
                    "available_in_pos": True,
                    "list_price": 211864.41,
                    "company_id": company.id,
                    "taxes_id": [(6, 0, tax.ids)],
                },
            ]
        )
        company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
            {
                "vat": "131793916",
                "phone": "809-555-0100",
                "email": "pos@example.com",
                "website": "https://pos.example",
            }
        )
        connect_timbro(company, timbro_fiscal_readiness_state="ready")
        cls._set_numbering_readiness({code: "ready" for code in ("31", "32", "34", "44", "45", "46")})
        cls.timbro_pricelist = pricelist
        cls.timbro_tax = tax

    @classmethod
    def _set_numbering_readiness(cls, statuses):
        company = cls.main_pos_config.company_id
        readiness = (
            cls.env["l10n_do_timbro.numbering_readiness"]
            .sudo()
            .with_context(
                l10n_do_timbro_readiness_internal=True,
            )
        )
        for code, status in statuses.items():
            row = readiness.search([("company_id", "=", company.id), ("document_type", "=", code)])
            if row:
                row.write({"status": status})
            else:
                readiness.create({"company_id": company.id, "document_type": code, "status": status})

    @classmethod
    def _create_timbro_config(cls, name, code, **values):
        cash_journal = cls.env["account.journal"].create(
            {
                "name": f"{name} Cash",
                "type": "cash",
                "company_id": cls.main_pos_config.company_id.id,
                "code": code,
            }
        )
        cash_method = cls.env["pos.payment.method"].create(
            {
                "name": f"{name} Cash",
                "journal_id": cash_journal.id,
                "type": "cash",
            }
        )
        return cls.env["pos.config"].create(
            {
                "name": name,
                "company_id": cls.main_pos_config.company_id.id,
                "payment_method_ids": [(6, 0, cash_method.ids)],
                "use_pricelist": True,
                "available_pricelist_ids": [(6, 0, cls.timbro_pricelist.ids)],
                "pricelist_id": cls.timbro_pricelist.id,
                "l10n_do_pos_fiscal_family": "e",
                **values,
            }
        )
