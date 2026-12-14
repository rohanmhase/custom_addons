from odoo import api, fields, models
from odoo.exceptions import ValidationError

YN_SELECTION = [
    ('yes', 'Y'),
    ('no', 'N'),
]


class ClinicInherit(models.Model):
    _inherit = 'clinic.clinic'

    audit_ids = fields.One2many(
        'researchayu.clinic.audit',
        'clinic_id',
        string='Clinic Audits',
    )
    audit_count = fields.Integer(
        string='Audits',
        compute='_compute_audit_count',
    )

    @api.depends('audit_ids')
    def _compute_audit_count(self):
        for clinic in self:
            clinic.audit_count = len(clinic.audit_ids)

    def action_view_audits(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Clinic Audits',
            'res_model': 'researchayu.clinic.audit',
            'view_mode': 'tree,kanban,form',
            'domain': [('clinic_id', '=', self.id)],
            'context': {'default_clinic_id': self.id},
        }


class ClinicTherapistInherit(models.Model):
    _inherit = 'clinic.therapist'

    def _compute_display_name(self):
        super()._compute_display_name()
        for rec in self:
            base_name = rec.display_name or rec.name or ''
            vendor_info = ''
            if 'vendor_id' in rec._fields and rec.vendor_id:
                val = rec.vendor_id
                if hasattr(val, 'id'):
                    vendor_info = f'{val.name} (Vendor ID: {val.id})'
                else:
                    vendor_info = f'Vendor ID: {val}'
            elif 'partner_id' in rec._fields and rec.partner_id:
                vendor_info = f'{rec.partner_id.name} (Vendor ID: {rec.partner_id.id})'

            if vendor_info and vendor_info not in base_name:
                rec.display_name = f'{base_name} - {vendor_info}'


class ClinicAudit(models.Model):
    _name = 'researchayu.clinic.audit'
    _description = 'ResearchAyu Clinic Operations & Performance Audit'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'audit_date desc, id desc'

    name = fields.Char(
        string='Audit Reference',
        required=True,
        copy=False,
        readonly=True,
        default='New',
    )
    state = fields.Selection(
        [
            ('draft', 'Draft'),
            ('submitted', 'Submitted'),
        ],
        string='Status',
        default='draft',
        required=True,
        tracking=True,
    )

    # Header Master Fields
    clinic_id = fields.Many2one(
        'clinic.clinic',
        string='Clinic Name',
        required=True,
        domain="[('is_closed', '=', False)]",
        tracking=True,
    )
    clinic_code = fields.Char(
        related='clinic_id.code',
        string='Clinic Code',
        store=True,
        readonly=True,
    )
    region_id = fields.Many2one(
        'clinic.region',
        related='clinic_id.region_id',
        string='Region',
        store=True,
        readonly=True,
    )
    hod_id = fields.Many2one(
        'hr.employee',
        string='HOD Name',
        required=True,
        readonly=True,
        default=lambda self: self.env.user.employee_id,
        tracking=True,
    )
    audit_date = fields.Date(
        string='Date of Audit',
        required=True,
        default=fields.Date.context_today,
        tracking=True,
    )
    audit_type = fields.Selection(
        [
            ('routine', 'Routine'),
            ('surprise', 'Surprise'),
            ('follow_up', 'Follow-up'),
        ],
        string='Audit Type',
        required=True,
        default='routine',
        tracking=True,
    )

    active = fields.Boolean(
        string='Active',
        default=True,
        tracking=True,
    )

    # 1. Clinic Infrastructure & Administration
    sec1_q1 = fields.Selection(YN_SELECTION, string='1. Clinic cleanliness and overall hygiene')
    sec1_q2 = fields.Selection(YN_SELECTION, string='2. Reception and waiting area properly maintained')
    sec1_q3 = fields.Selection(YN_SELECTION, string='3. Consultation rooms clean and organized')
    sec1_q4 = fields.Selection(YN_SELECTION, string='4. Therapy rooms clean and sanitized')
    sec1_q5 = fields.Selection(YN_SELECTION, string='5. Washrooms clean and hygienic')
    sec1_q6 = fields.Selection(YN_SELECTION, string='6. AC, lighting, printer, Wifi, and other equipment functional')
    sec1_q7 = fields.Selection(YN_SELECTION, string='7. Signage, branding and display materials maintained')
    sec1_q8 = fields.Selection(YN_SELECTION, string='8. Clinic documents properly maintained')
    sec1_q9 = fields.Selection(YN_SELECTION, string='9. Stock and inventory properly maintained')
    sec1_q10 = fields.Selection(YN_SELECTION, string='10. Fire safety and emergency arrangements available')
    sec1_remarks = fields.Text(string='Additional Remarks (Infrastructure & Admin)')

    # 2. BM - Business Manager Audit
    sec2_q1 = fields.Selection(YN_SELECTION, string='1. Patient greeting and reception process followed')
    sec2_q2 = fields.Selection(YN_SELECTION, string='2. Patient appointment confirmation done')
    sec2_q3 = fields.Selection(YN_SELECTION, string='3. Patient entry accurately updated on HUB')
    sec2_q4 = fields.Selection(YN_SELECTION, string='4. Patient handover to CS properly executed')
    sec2_q5 = fields.Selection(YN_SELECTION, string='5. Daily consultation targets achieved')
    sec2_q6 = fields.Selection(YN_SELECTION, string='6. Follow-ups and missed appointments tracked')
    sec2_q7 = fields.Selection(YN_SELECTION, string='7. Patient feedback and complaints addressed')
    sec2_q8 = fields.Selection(YN_SELECTION, string='8. Daily revenue and collection records updated')
    sec2_q9 = fields.Selection(YN_SELECTION, string='9. Coordination with Presales and CS maintained')
    sec2_q10 = fields.Selection(YN_SELECTION, string='10. Patient consent obtained wherever required')
    sec2_remarks = fields.Text(string='Additional Remarks (Business Manager Audit)')

    # 3. CS - Consultation & Clinical Audit
    sec3_q1 = fields.Selection(YN_SELECTION, string='1. Patient greeted and introduced appropriately')
    sec3_q2 = fields.Selection(YN_SELECTION, string='2. Detailed patient history documented')
    sec3_q3 = fields.Selection(YN_SELECTION, string='3. Clinical examination conducted appropriately')
    sec3_q4 = fields.Selection(YN_SELECTION, string='4. Previous reports reviewed and explained')
    sec3_q5 = fields.Selection(YN_SELECTION, string='5. Diagnosis and treatment plan documented')
    sec3_q6 = fields.Selection(YN_SELECTION, string='6. Treatment options explained to patients')
    sec3_q7 = fields.Selection(YN_SELECTION, string='7. Patient queries and concerns addressed')
    sec3_q8 = fields.Selection(YN_SELECTION, string='8. Prescription and clinical records updated on HUB')
    sec3_q9 = fields.Selection(YN_SELECTION, string='9. Follow-up consultation plan documented')
    sec3_q10 = fields.Selection(YN_SELECTION, string='10. Monthly consultation targets achieved')
    sec3_remarks = fields.Text(string='Additional Remarks (Consultation & Clinical)')

    # 4. RS - Research & Therapy Audit
    sec4_q1 = fields.Selection(YN_SELECTION, string='1. Therapy initiated as per RS prescription')
    sec4_q2 = fields.Selection(YN_SELECTION, string='2. Therapy SOPs strictly followed')
    sec4_q3 = fields.Selection(YN_SELECTION, string='3. Therapist hygiene and grooming maintained')
    sec4_q4 = fields.Selection(YN_SELECTION, string='4. Therapy equipment and instruments sanitized')
    sec4_q5 = fields.Selection(YN_SELECTION, string='5. Therapy materials and medicines available')
    sec4_q6 = fields.Selection(YN_SELECTION, string='6. Patient therapy records updated on HUB')
    sec4_q7 = fields.Selection(YN_SELECTION, string='7. Progress and clinical observations documented')
    sec4_q8 = fields.Selection(YN_SELECTION, string='8. Therapy completion and follow-up documented')
    sec4_q9 = fields.Selection(YN_SELECTION, string='9. Daily therapy targets achieved')
    sec4_q10 = fields.Selection(YN_SELECTION, string='10. Clinical data updated on HUB')
    sec4_remarks = fields.Text(string='Additional Remarks (Research & Therapy)')

    # 5. Patient Experience & Journey Audit
    sec5_q1 = fields.Selection(YN_SELECTION, string='1. Patient greeted warmly upon arrival')
    sec5_q2 = fields.Selection(YN_SELECTION, string='2. Waiting time within acceptable limits')
    sec5_q3 = fields.Selection(YN_SELECTION, string='3. Smooth handover between BM, CS and RS')
    sec5_q4 = fields.Selection(YN_SELECTION, string='4. Patient guided throughout the clinic journey')
    sec5_q5 = fields.Selection(YN_SELECTION, string='5. Clear communication regarding treatment and charges')
    sec5_q6 = fields.Selection(YN_SELECTION, string='6. Patient concerns addressed promptly')
    sec5_q7 = fields.Selection(YN_SELECTION, string='7. Patient privacy and confidentiality maintained')
    sec5_q8 = fields.Selection(YN_SELECTION, string='8. Patient feedback collected after consultation/therapy')
    sec5_q9 = fields.Selection(YN_SELECTION, string='9. No unresolved patient complaints')
    sec5_q10 = fields.Selection(YN_SELECTION, string='10. Overall patient experience satisfactory')
    sec5_remarks = fields.Text(string='Additional Remarks (Patient Experience)')

    # 6. Staff Management & Discipline
    sec6_q1 = fields.Selection(YN_SELECTION, string='1. Staff attendance and punctuality')
    sec6_q2 = fields.Selection(YN_SELECTION, string='2. Proper grooming and professional attire')
    sec6_q3 = fields.Selection(YN_SELECTION, string='3. Department-wise staff availability')
    sec6_q4 = fields.Selection(YN_SELECTION, string='4. Leave and weekly-off policy compliance')
    sec6_q5 = fields.Selection(YN_SELECTION, string='5. Daily meetings and team updates conducted')
    sec6_q6 = fields.Selection(YN_SELECTION, string='6. Interdepartmental coordination maintained')
    sec6_q7 = fields.Selection(YN_SELECTION, string='7. Staff aware of individual targets and responsibilities')
    sec6_q8 = fields.Selection(YN_SELECTION, string='8. No internal conflicts affecting clinic operations')
    sec6_q9 = fields.Selection(YN_SELECTION, string='9. Training and development compliance')
    sec6_q10 = fields.Selection(YN_SELECTION, string='10. Professional behaviour and communication')
    sec6_remarks = fields.Text(string='Additional Remarks (Staff Management)')

    # 7. Business Performance & Compliance
    sec7_q1 = fields.Selection(YN_SELECTION, string='1. Monthly consultation targets vs achievement')
    sec7_q2 = fields.Selection(YN_SELECTION, string='2. Monthly therapy targets vs achievement')
    sec7_q3 = fields.Selection(YN_SELECTION, string='3. Revenue targets vs achievement')
    sec7_q4 = fields.Selection(YN_SELECTION, string='4. Conversion from consultation to therapy')
    sec7_q5 = fields.Selection(YN_SELECTION, string='5. Patient revisit and retention tracking')
    sec7_q6 = fields.Selection(YN_SELECTION, string='6. No-recovery patient tracking and follow-up')
    sec7_q7 = fields.Selection(YN_SELECTION, string='7. Discounts and concessions authorized')
    sec7_q8 = fields.Selection(YN_SELECTION, string='8. Cash and digital payment reconciliation')
    sec7_q9 = fields.Selection(YN_SELECTION, string='9. Patient data accuracy on HUB')
    sec7_q10 = fields.Selection(YN_SELECTION, string='10. Compliance with company policies and SOPs')
    sec7_remarks = fields.Text(string='Additional Remarks (Business Performance)')

    # 8. Audit Observation & Corrective Action Plan
    observation_ids = fields.One2many(
        'researchayu.clinic.audit.observation',
        'audit_id',
        string='Observations & Corrective Actions',
    )

    # 9. Final Audit Assessment
    overall_performance = fields.Selection(
        [
            ('excellent', 'Excellent'),
            ('satisfactory', 'Satisfactory'),
            ('needs_improvement', 'Needs improvement'),
            ('unsatisfactory', 'Unsatisfactory'),
        ],
        string='Overall Clinic Performance',
        tracking=True,
    )
    critical_observations = fields.Text(
        string='Any critical observations?',
        help='Free-text description of any critical observations requiring immediate escalation.',
    )
    closure_target_date = fields.Date(string='Target date for closure of observations')

    # Computed Audit KPIs
    yes_count = fields.Integer(string='Yes (Y) Count', compute='_compute_audit_metrics', store=True)
    no_count = fields.Integer(string='No (N) Count', compute='_compute_audit_metrics', store=True)
    compliance_score = fields.Float(string='Compliance (%)', compute='_compute_audit_metrics', store=True)
    observations_count = fields.Integer(
        string='Observations',
        compute='_compute_observations_count',
    )

    @api.depends(
        *[f'sec{s}_q{q}' for s in range(1, 8) for q in range(1, 11)]
    )
    def _compute_audit_metrics(self):
        question_fields = [f'sec{s}_q{q}' for s in range(1, 8) for q in range(1, 11)]
        for rec in self:
            yes_total = 0
            no_total = 0
            for fname in question_fields:
                val = getattr(rec, fname)
                if val == 'yes':
                    yes_total += 1
                elif val == 'no':
                    no_total += 1
            answered = yes_total + no_total
            rec.yes_count = yes_total
            rec.no_count = no_total
            rec.compliance_score = round((yes_total / answered) * 100.0, 1) if answered else 0.0

    @api.depends('observation_ids')
    def _compute_observations_count(self):
        for rec in self:
            rec.observations_count = len(rec.observation_ids)

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('name', 'New') == 'New':
                vals['name'] = (
                    self.env['ir.sequence'].next_by_code('researchayu.clinic.audit') or 'New'
                )
        return super().create(vals_list)

    def action_submit(self):
        for rec in self:
            rec.state = 'submitted'
            for obs in rec.observation_ids:
                target_user = False
                if obs.department_type == 'hr':
                    target_user = obs.responsible_user_id
                elif obs.department_type == 'therapist' and obs.responsible_therapist_id:
                    target_user = getattr(obs.responsible_therapist_id, 'user_id', False)
                    if not target_user and getattr(obs.responsible_therapist_id, 'employee_id', False):
                        target_user = obs.responsible_therapist_id.employee_id.user_id

                if target_user and obs.deadline:
                    rec.activity_schedule(
                        'mail.mail_activity_data_todo',
                        date_deadline=obs.deadline,
                        summary=f'Clinic Audit CAPA: {obs.observation}',
                        note=obs.corrective_action or '',
                        user_id=target_user.id,
                    )

    def action_reset_draft(self):
        self.write({'state': 'draft'})

    def unlink(self):
        active_records = self.filtered('active')
        if active_records:
            active_records.write({'active': False})
            for rec in active_records:
                rec.message_post(body='Audit archived instead of permanently deleted.')
        return True

class ClinicAuditObservation(models.Model):
    _name = 'researchayu.clinic.audit.observation'
    _description = 'Audit Observation & Corrective Action Plan'
    _order = 'sequence, id'

    audit_id = fields.Many2one(
        'researchayu.clinic.audit',
        string='Clinic Audit',
        required=True,
        ondelete='cascade',
    )
    sequence = fields.Integer(default=10)
    observation = fields.Char(string='Observation / Gap', required=True)
    department_type = fields.Selection(
        [
            ('hr', 'HR Department'),
            ('therapist', 'Therapist'),
        ],
        string='Dept. Type',
        default='hr',
        required=True,
    )
    department_id = fields.Many2one(
        'hr.department',
        string='Department',
    )
    department_display = fields.Char(
        string='Department',
        compute='_compute_department_display',
        store=True,
    )
    corrective_action = fields.Char(string='Corrective Action', required=True)
    available_user_ids = fields.Many2many(
        'res.users',
        compute='_compute_available_user_ids',
    )
    responsible_user_id = fields.Many2one(
        'res.users',
        string='Responsible Person',
        domain="[('id', 'in', available_user_ids)]",
    )
    responsible_therapist_id = fields.Many2one(
        'clinic.therapist',
        string='Responsible Person',
    )
    responsible_display = fields.Char(
        string='Responsible Person',
        compute='_compute_responsible_display',
        store=True,
    )
    deadline = fields.Date(string='Deadline', required=True)

    @api.depends('department_type', 'department_id')
    def _compute_available_user_ids(self):
        for rec in self:
            if rec.department_type == 'hr' and rec.department_id:
                employees = self.env['hr.employee'].search([
                    ('department_id', '=', rec.department_id.id),
                    ('user_id', '!=', False),
                ])
                rec.available_user_ids = employees.mapped('user_id')
            else:
                rec.available_user_ids = self.env['res.users'].search([('share', '=', False)])

    @api.depends('department_type', 'department_id')
    def _compute_department_display(self):
        for rec in self:
            if rec.department_type == 'therapist':
                rec.department_display = 'Therapist'
            else:
                rec.department_display = rec.department_id.name or ''

    @api.depends('department_type', 'responsible_user_id', 'responsible_therapist_id')
    def _compute_responsible_display(self):
        for rec in self:
            if rec.department_type == 'therapist':
                rec.responsible_display = rec.responsible_therapist_id.display_name or ''
            else:
                rec.responsible_display = rec.responsible_user_id.name or ''

    @api.onchange('department_type', 'department_id')
    def _onchange_department_selection(self):
        if self.department_type == 'therapist':
            self.department_id = False
            self.responsible_user_id = False
        else:
            self.responsible_therapist_id = False
            if self.responsible_user_id and self.responsible_user_id not in self.available_user_ids:
                self.responsible_user_id = False

    @api.constrains('department_type', 'department_id', 'responsible_user_id', 'responsible_therapist_id')
    def _check_responsible_required(self):
        for rec in self:
            if rec.department_type == 'hr':
                if not rec.department_id:
                    raise ValidationError('Please select an HR Department.')
                if not rec.responsible_user_id:
                    raise ValidationError('Please select a Responsible Person from the department.')
            elif rec.department_type == 'therapist' and not rec.responsible_therapist_id:
                raise ValidationError('Please select a Therapist under Responsible Person.')