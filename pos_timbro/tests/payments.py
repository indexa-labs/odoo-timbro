TEST_KEY = "sk_test_odoo_native"


def set_payments_key(company, key=TEST_KEY):
    company.sudo().timbro_payments_key = key
