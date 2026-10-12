{
    "name": "Timbro connection",
    "summary": "Connect the company to Timbro for electronic invoicing and online payments",
    "version": "20.0.1.0.0",
    "category": "Accounting/Localizations",
    "author": "INDEXA SRL",
    "license": "LGPL-3",
    "website": "https://timbro.do",
    "depends": ["account"],
    "external_dependencies": {"python": ["timbro-invoices>=0.14,<0.15"]},
    "data": [
        "security/ir.access.csv",
        "data/ir_cron_data.xml",
        "views/res_config_settings_views.xml",
    ],
    "installable": True,
    "application": False,
}
