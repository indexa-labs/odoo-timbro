from ..models.readiness_projection import DOCUMENT_TYPES

BILLING_KEY = "tmb_sandbox_MDEyMzQ1Njc4OWFiY2RlZg.MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY"
SOURCE_ID = "11111111-1111-4111-8111-111111111111"
ISSUER_ID = "22222222-2222-4222-8222-222222222222"
ISSUER_TAX_ID = "131793916"


def numbering_readiness(*, ready=("32",), issuer_tax_id=ISSUER_TAX_ID):
    documents = {}
    for document_type in DOCUMENT_TYPES:
        if document_type in ready:
            documents[f"e{document_type}"] = {
                "document_type": document_type,
                "status": "ready",
                "selected": {
                    "authorization_id": f"authorization-e{document_type}",
                    "state": "active",
                    "starts_at": "1",
                    "ends_at": "10000",
                    "verified_next_unused": {"kind": "sequence", "sequence": "17"},
                    "next_available_sequence": "17",
                    "remaining_capacity": 9984,
                    "expires_on": "31-12-2028",
                },
                "unavailable_reason": None,
            }
        else:
            documents[f"e{document_type}"] = {
                "document_type": document_type,
                "status": "action_required",
                "selected": None,
                "unavailable_reason": "authorization_missing",
            }
    return {
        "object": "fiscal_number_authorization_readiness",
        "source_connection_id": SOURCE_ID,
        "legal_issuer_id": ISSUER_ID,
        "issuer_tax_id": issuer_tax_id,
        "environment": "sandbox",
        "effective_on": "2026-09-11",
        "documents": documents,
    }


def custody_readiness(status="ready"):
    return {
        "organization_id": "33333333-3333-4333-8333-333333333333",
        "legal_issuer_id": ISSUER_ID,
        "environment": "sandbox",
        "status": status,
    }


def connect_timbro(company, *, key=BILLING_KEY, **values):
    """Store a billing key and a connected identity without calling Timbro."""
    env = company.env
    Key = env["l10n_do_timbro.billing_key"].sudo()
    Key.search([("company_id", "=", company.id)]).unlink()
    Key.create({"company_id": company.id, "secret": key})
    company.sudo().with_context(l10n_do_timbro_connection_internal=True).write(
        {
            "timbro_source_connection_id": SOURCE_ID,
            "timbro_environment": "sandbox",
            "timbro_database_uuid": env["ir.config_parameter"].sudo().get_str("database.uuid"),
            "timbro_connection_state": "connected",
            "timbro_issuer_tax_id": company._timbro_company_tax_id() or False,
            **values,
        }
    )
