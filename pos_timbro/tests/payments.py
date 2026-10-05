TEST_KEY = "sk_test_odoo_native"


def set_payments_key(company, key=TEST_KEY):
    company.env["pos_timbro.payments_key"].sudo().create({"company_id": company.id, "secret": key})
