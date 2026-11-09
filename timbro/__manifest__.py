{
    "name": "Timbro Connection",
    "summary": "Connect the company to Timbro for electronic invoicing and online payments",
    "version": "20.0.1.3.0",
    "category": "Accounting/Localizations",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://timbro.do",
    "depends": ["account"],
    "external_dependencies": {"python": ["timbro-invoices[integration]>=0.22.0,<0.23", "cryptography>=42"]},
    "data": [
        "security/ir.access.csv",
        "data/ir_cron_data.xml",
        "views/res_config_settings_views.xml",
        "views/sign_in_templates.xml",
    ],
    "installable": True,
    "application": False,
}
