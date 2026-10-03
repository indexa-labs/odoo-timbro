# Copyright 2026 Timbro contributors
# SPDX-License-Identifier: LGPL-3.0-or-later

import json

from odoo import _
from odoo.exceptions import UserError
from odoo.tools import SQL
from timbro_invoices.schema import validate_contract_schema


def migrate(cr, version):
    if not version:
        return

    cr.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'ir_attachment'"
    )
    attachment_columns = {row[0] for row in cr.fetchall()}
    cr.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = current_schema() AND table_name = 'l10n_do_timbro_outbox'"
    )
    outbox_columns = {row[0] for row in cr.fetchall()}
    cr.execute(
        "SELECT payload_json, source_id, source_version, source_connection_id, environment, service_origin "
        "FROM l10n_do_timbro_outbox"
    )
    unsafe_requests = 0
    for payload, source_id, source_version, connection, environment, origin in cr.fetchall():
        try:
            request = json.loads(payload)
            validate_contract_schema("InvoiceRequest", request)
            source = request.get("source")
            valid = (
                isinstance(source, dict)
                and source.get("id") == source_id
                and source.get("version") == source_version
                and bool(source_id and source_version and connection and environment and origin)
            )
        except (ValueError, TypeError, AttributeError):
            valid = False
        unsafe_requests += not valid

    outbound = SQL("timbro_artifact_kind IN ('signed_complete_document', 'printed_representation')")
    if "timbro_invoice_id" not in attachment_columns:
        cr.execute(SQL("SELECT count(*) FROM ir_attachment WHERE %s", outbound))
        unsafe_files = cr.fetchone()[0]
    else:
        pos_owner = (
            SQL(
                " OR (a.res_model = 'pos.order' AND o.pos_order_id = a.res_id AND o.move_id IS NULL "
                "AND EXISTS (SELECT 1 FROM pos_order p WHERE p.id = a.res_id AND p.company_id = a.company_id))"
            )
            if "pos_order_id" in outbox_columns
            else SQL("")
        )
        move_owner = SQL(
            "a.res_model = 'account.move' AND o.move_id = a.res_id "
            "AND EXISTS (SELECT 1 FROM account_move m WHERE m.id = a.res_id AND m.company_id = a.company_id)"
        )
        if "pos_order_id" in outbox_columns:
            move_owner = SQL("%s AND o.pos_order_id IS NULL", move_owner)
        cr.execute(
            SQL(
                """
            SELECT a.company_id, a.timbro_invoice_id, a.timbro_artifact_kind,
                   a.timbro_operation_id,
                   (SELECT count(*) FROM l10n_do_timbro_outbox o
                    WHERE o.company_id = a.company_id AND o.operation_id = a.timbro_operation_id
                      AND ((%s)%s))
            FROM ir_attachment a WHERE %s
            """,
                move_owner,
                pos_owner,
                outbound,
            )
        )
        files = cr.fetchall()
        identities = {}
        for company, invoice, kind, _operation, _owners in files:
            identity = (company, invoice, kind)
            identities[identity] = identities.get(identity, 0) + 1
        unsafe_files = sum(
            not company
            or not invoice
            or invoice != operation
            or owners != 1
            or identities[(company, invoice, kind)] != 1
            for company, invoice, kind, operation, owners in files
        )

    if unsafe_requests or unsafe_files:
        raise UserError(
            # A pre-upgrade script has no model environment.
            # pylint: disable-next=prefer-env-translation
            _(
                "Invoice upgrade refused: "
                "%(requests)s retained requests and %(files)s outbound files need reconciliation. "
                "Keep the previous connector running. Reconcile the original Source connection and source ID/version, "
                "then complete the one-time retained-data cutover in odoo-timbro issue #26 before upgrading. "
                "Do not reset fiscal records or resubmit uncertain requests.",
                requests=unsafe_requests,
                files=unsafe_files,
            )
        )
