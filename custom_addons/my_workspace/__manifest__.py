{
    "name": "My Workspace — Organizational Command & KPI Hub",
    "version": "17.0.1.0.0",
    "category": "Operations/Productivity",
    "summary": "Hierarchical org workspace with live Metabase KPI sync and self-serve department OKRs",
    "author": "ResearchAyu Systems",
    "depends": ["patient_management", "hr", "base", "mail"],
    "data": [
        "data/workspace_rule_engine_cron.xml",
        "data/workspace_cron.xml",
        "security/ir.model.access.csv",
        "data/workspace_seed.xml",
        "views/workspace_views.xml",
        "views/workspace_rule_builder_views.xml",
        "security/my_workspace_security.xml",
            "data/workspace_transfer_cron.xml",
            "views/workspace_transfer_views.xml",
    ],
    "assets": {
        "web.assets_backend": [
            "my_workspace/static/src/scss/workspace_dashboard.scss",
            "my_workspace/static/src/js/workspace_dashboard.js",
            "my_workspace/static/src/xml/workspace_dashboard.xml",
        ],
    },
    "installable": True,
    "application": True,
    "license": "LGPL-3",
}
