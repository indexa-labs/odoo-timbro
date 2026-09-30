# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo.exceptions import AccessError
from odoo.tests.common import TransactionCase, tagged


@tagged("post_install", "-at_install")
class FiscalProjectionTranslationTests(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("es_ES")
        cls.env["ir.module.module"].search(
            [
                ("name", "=", "l10n_do_timbro"),
            ]
        )._update_translations(filter_lang="es_ES")
        cls.env.ref("base.DOP").active = True
        cls.company = cls.env["res.company"].create(
            {
                "name": "Fiscal projection translation test",
                "country_id": cls.env.ref("base.do").id,
                "currency_id": cls.env.ref("base.DOP").id,
                "vat": "131793916",
            }
        )
        cls.env.user.company_ids |= cls.company
        cls.env["account.chart.template"].try_loading("do", cls.company, install_demo=False)
        cls.env = cls.env(context={**cls.env.context, "allowed_company_ids": cls.company.ids})
        cls.company = cls.company.with_env(cls.env)
        cls.journal = cls.env["account.journal"].search(
            [
                ("company_id", "=", cls.company.id),
                ("type", "=", "general"),
            ],
            limit=1,
        )
        if not cls.journal:
            raise AssertionError("The Dominican chart must provide a general journal")
        cls.move = (
            cls.env["account.move"]
            .sudo()
            .with_company(cls.company)
            .create(
                {
                    "move_type": "entry",
                    "company_id": cls.company.id,
                    "journal_id": cls.journal.id,
                }
            )
        )

    def test_projection_metadata_action_and_guard_are_translated(self):
        move_model = self.env["account.move"]
        metadata = {
            language: move_model.with_context(lang=language).fields_get(
                ["timbro_operation_status"],
                attributes=["string", "selection"],
            )["timbro_operation_status"]
            for language in ("en_US", "es_ES")
        }
        self.assertEqual(metadata["en_US"]["string"], "Timbro status")
        self.assertEqual(metadata["es_ES"]["string"], "Estado en Timbro")
        self.assertIn(("accepted_with_findings", "Accepted with findings"), metadata["en_US"]["selection"])
        self.assertIn(("accepted_with_findings", "Aceptado con observaciones"), metadata["es_ES"]["selection"])
        accepted_at = "2026-09-30T16:00:00Z"
        self.assertEqual(self.move._fields["timbro_accepted_at"].type, "char")
        self.move.sudo().with_context(l10n_do_timbro_internal_projection=True).write(
            {
                "timbro_accepted_at": accepted_at,
            }
        )
        self.assertEqual(self.move.timbro_accepted_at, accepted_at)

        self.assertEqual(
            self.move.with_context(lang="en_US").action_timbro_artifacts()["name"],
            "Fiscal artifacts",
        )
        self.assertEqual(
            self.move.with_context(lang="es_ES").action_timbro_artifacts()["name"],
            "Archivos fiscales",
        )

        for language, message in (
            ("en_US", "Only the Timbro connection can update these fiscal details."),
            ("es_ES", "Solo la conexión de Timbro puede actualizar estos datos fiscales."),
        ):
            with self.subTest(language=language):
                with self.assertRaisesRegex(AccessError, message):
                    move_model.with_context(lang=language).create(
                        {
                            "timbro_operation_status": "accepted",
                        }
                    )
