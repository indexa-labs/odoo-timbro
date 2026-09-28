# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

from odoo import api, models


DOCUMENT_TYPE_XMLIDS = {
    "31": "l10n_do.ecf_31",
    "32": "l10n_do.ecf_32",
    "33": "l10n_do.ecf_33",
    "34": "l10n_do.ecf_34",
    "41": "l10n_do_timbro.l10n_do_document_type_e41",
    "43": "l10n_do_timbro.l10n_do_document_type_e43",
    "44": "l10n_do_timbro.l10n_do_document_type_e44",
    "45": "l10n_do_timbro.l10n_do_document_type_e45",
    "46": "l10n_do_timbro.l10n_do_document_type_e46",
    "47": "l10n_do_timbro.l10n_do_document_type_e47",
}
DOCUMENT_TYPE_NAMES = {
    "31": "Factura de Crédito Fiscal",
    "32": "Factura de Consumo",
    "33": "Nota de Débito",
    "34": "Nota de Crédito",
    "41": "Comprobante de Compras",
    "43": "Comprobante para Gastos Menores",
    "44": "Comprobante para Regímenes Especiales",
    "45": "Factura Gubernamental",
    "46": "Factura de Exportación",
    "47": "Comprobante para Pagos al Exterior",
}


class L10nLatamDocumentType(models.Model):
    _inherit = "l10n_latam.document.type"

    @api.model
    def _timbro_for_code(self, code):
        xmlid = DOCUMENT_TYPE_XMLIDS.get(code)
        return self.env.ref(xmlid) if xmlid else self.browse()
