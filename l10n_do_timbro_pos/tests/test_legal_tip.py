# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later
"""The legal tip on a Dominican register's presets, with the Dominican chart's taxes and positions."""

from unittest.mock import patch

from odoo import Command
from odoo.addons.l10n_do_fiscal.tests.common import fake_taxpayer_directory
from odoo.addons.l10n_do_timbro.tests.common import fake_timbro
from odoo.tests import tagged

from .common import TimbroPosTourCommon


@tagged("post_install", "-at_install")
class LegalTipTourTests(TimbroPosTourCommon):
    @classmethod
    @TimbroPosTourCommon.setup_country("do")
    def setUpClass(cls):
        super().setUpClass()
        company = cls.main_pos_config.company_id
        chart = cls.env["account.chart.template"].with_company(company)
        # A restaurant adds the legal tip to what it sells, taxed or exempt, the delivery fee included.
        tip = chart.ref("tax_tip_sale")
        taxes = chart.ref("tax_18_sale") | tip
        takeaway = chart.ref("position_restaurant_takeout")
        fee = cls.env["product.product"].create(
            [
                {
                    "name": "Pizza de prueba",
                    "available_in_pos": True,
                    "list_price": 100,
                    "company_id": company.id,
                    "taxes_id": [Command.set(taxes.ids)],
                },
                {
                    "name": "Agua de prueba",
                    "available_in_pos": True,
                    "list_price": 50,
                    "company_id": company.id,
                    "taxes_id": [Command.set((chart.ref("tax_0_sale") | tip).ids)],
                },
                {
                    "name": "Entrega de prueba",
                    "type": "service",
                    "list_price": 100,
                    "company_id": company.id,
                    "taxes_id": [Command.set(taxes.ids)],
                },
            ]
        )[-1]
        Preset = cls.env["pos.preset"]
        dine_in = Preset.create({"name": "Comer aquí"})
        presets = (
            dine_in
            | Preset.create({"name": "Para llevar", "fiscal_position_id": takeaway.id})
            | Preset.create(
                {
                    "name": "Entrega",
                    "fiscal_position_id": takeaway.id,
                    "service_fee": True,
                    "service_fee_type": "fixed",
                    "service_fee_amount": fee.list_price,
                    "service_fee_product_id": fee.id,
                }
            )
        )
        cls.config = cls._create_timbro_config(
            "Caja Timbro",
            "TCSH",
            use_presets=True,
            default_preset_id=dine_in.id,
            available_preset_ids=[Command.set(presets.ids)],
        )

    def setUp(self):
        super().setUp()
        self.timbro = self.enterContext(fake_timbro())
        self.enterContext(fake_taxpayer_directory({}))
        self.enterContext(patch.object(self.env.cr, "commit", lambda: None))

    def test_the_legal_tip_is_charged_on_dine_in_and_not_on_takeaway_or_delivery(self):
        self.start_pos_tour("l10n_do_timbro_pos_legal_tip_by_preset", pos_config=self.config)
        self.env["l10n_do_timbro.outbox"]._cron_drain()

        orders = self.env["pos.order"].search([("config_id", "=", self.config.id)], order="id")
        self.assertEqual(orders.preset_id.mapped("name"), ["Comer aquí", "Para llevar", "Entrega"])
        # Código de Trabajo, Ley 16-92, art. 228: the 10% applies to food and drink consumed on the premises.
        self.assertEqual(
            [
                (
                    request["expectedTotals"]["tax"],
                    request["expectedTotals"]["total"],
                    [item.get("legalTip", False) for item in request["items"]],
                )
                for request in self.timbro.created
            ],
            [
                ("28.00", "128.00", [True]),
                ("18.00", "168.00", [False, False]),
                ("33.25", "218.00", [False, False]),
            ],
        )
