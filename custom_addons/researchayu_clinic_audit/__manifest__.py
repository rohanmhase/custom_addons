{
    'name': 'ResearchAyu - Clinic Audit Checklist',
    'version': '17.0.1.0.0',
    'category': 'Healthcare',
    'summary': 'Mobile-friendly horizontal HOD Clinic Operations & Performance Audit module',
    'description': """
        Digitizes the ResearchAyu HOD Clinic Operations & Performance Audit Checklist:
        - Integrated directly with existing clinic.clinic master data
        - 70 structured Y/N audit checkpoints across 7 operational domains
        - Corrective Action Plan (CAPA) tracker with responsible users and deadlines
        - Final assessment & HOD audit guidelines
        - Responsive horizontal layout optimized for desktop, tablet, and mobile devices
    """,
    'author': 'ResearchAyu',
    'depends': ['base', 'mail', 'hr', 'clinic_management'],
    'data': [
        'security/clinic_audit_security.xml',
        'security/ir.model.access.csv',
        'data/ir_sequence_data.xml',
        'views/clinic_audit_views.xml',
        'views/menu_views.xml',
    ],
    'assets': {
        'web.assets_backend': [
            'researchayu_clinic_audit/static/src/scss/clinic_audit.scss',
        ],
    },
    'installable': True,
    'application': False,
    'license': 'LGPL-3',
}