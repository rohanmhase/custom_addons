# -*- coding: utf-8 -*-
{
    "name": "Rent & Agreements",
    "version": "17.0.2.2.0",
    "summary": "Rent agreements with multiple owners, period-wise rent, manual payment log with UTR, "
               "licences and configurable expiry reminders. Locations are fetched automatically "
               "from the clinic and warehouse masters (one-way, nothing is written back).",
    "category": "Services",
    "author": "Custom",
    "license": "LGPL-3",
    "depends": ["base", "mail", "stock"],
    "external_dependencies": {
        "python": ["boto3", "openpyxl"],
    },
    "data": [
        "security/rent_agreements_security.xml",
        "security/ir.model.access.csv",
        "data/ir_sequence_data.xml",
        "data/rent_config_data.xml",
        "data/mail_template_data.xml",
        "data/ir_cron_data.xml",
        "data/lang_date_format.xml",
        "views/rent_location_views.xml",
        "views/rent_config_views.xml",
        "views/rent_owner_views.xml",
        "views/rent_agreement_views.xml",
        "views/rent_payment_import_views.xml",
        "views/rent_payment_views.xml",
        "views/rent_license_views.xml",
        "views/rent_s3_attachment_views.xml",
        "views/rent_payment_sheet_views.xml",
        "wizard/rent_renew_wizard_views.xml",
        "wizard/license_renew_wizard_views.xml",
        "views/menu_views.xml",
    ],
    "demo": [
        "demo/demo_data.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "rent_agreements/static/src/css/rent_agreements.css",
        ],
    },
    "post_init_hook": "post_init_hook",
    "installable": True,
    "application": True,
    "auto_install": False,
}
