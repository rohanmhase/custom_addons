from odoo import _, models, fields, api, tools
from odoo.exceptions import UserError, ValidationError
from datetime import date, timedelta
from markupsafe import Markup


class PETPatientStatus(models.Model):
    _name = 'pet.patient.status'
    _description = 'Patient Treatment Status'

    name = fields.Char(string="Status Name", required=True)
    active = fields.Boolean(default=True)

    def init(self):
        # FIXED: Ensure only actual Treatment Statuses are generated
        default_statuses = [
            'Continue Treatment', 'Planning to Stop',
            'Stopped', 'Not Started', 'Completed', 'Maintenance'
        ]
        for status in default_statuses:
            if not self.search([('name', '=', status)]):
                self.create({'name': status})


class PETCategory(models.Model):
    _name = 'pet.category'
    _description = 'PET Category'
    name = fields.Char(string="Category Name", required=True)

    def init(self):
        # 1. Forcefully rename the incorrect database typo to the proper name
        incorrect_categories = self.search([('name', 'ilike', 'not enrolled')])
        for cat in incorrect_categories:
            cat.write({'name': 'Not Enrolled'})

        # 2. Guarantee the 4 exact master categories exist safely in the database
        master_categories = ['Active', 'Drop-off', 'Not Enrolled', 'Completed']
        for cat_name in master_categories:
            if not self.search([('name', '=', cat_name)]):
                self.create({'name': cat_name})


class PETSubCategory(models.Model):
    _name = 'pet.subcategory'
    _description = 'PET Sub Category'
    category_id = fields.Many2one('pet.category', string="Category", required=True, ondelete='cascade')
    name = fields.Char(string="Sub Category Name", required=True)


def _generate_clinic_time_slots():
    slots=[]
    for h in range(8,22):
        for m in (0,30):
            period = 'AM' if h < 12 else 'PM'
            disp_h = h % 12 or 12
            slot_str = f"{disp_h:02d}:{m:02d} {period}"
            slots.append((slot_str, slot_str))
    return slots

CLINIC_TIME_SLOTS = _generate_clinic_time_slots()


# =========================================================================
# THE UNIFIED SLA TICKETING SYSTEM
# =========================================================================
class PetEscalationTicket(models.Model):
    _name = 'pet.escalation.ticket'
    _description = 'PET Escalation Ticket'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'create_date desc'
    _rec_name = 'ticket_sequence'

    ticket_sequence = fields.Char(string="Ticket ID", required=True, copy=False, readonly=True, default="New")
    patient_id = fields.Many2one('clinic.patient', string="Patient", required=True, readonly=True)
    pet_record_id = fields.Many2one('pet.record', string="PET Dashboard", required=True, readonly=True)
    bm_log_id = fields.Many2one('bm.followup.log', string="BM Log", readonly=True)

    ticket_type = fields.Selection([
        ('bm', 'Business Manager'),
        ('cs', 'Consultation Specialist'),
        ('admin', 'Admini'),
        ('rs', 'Regeneration Specialist'),
        ('therapist', 'Therapist')
    ], string="Ticket Department", default='bm', required=True, tracking=True)

    pet_agent_id = fields.Many2one('res.users', string="Raised By (PET)", readonly=True)

    # DATABASE INTEGRITY SAFEGUARD: Kept exact column name to protect historical rows
    assigned_bm_id = fields.Many2one('res.users', string="Assigned To", readonly=True)

    status = fields.Selection([
        ('pending', 'Pending Action'),
        ('overdue', 'Overdue (SLA Breached)'),
        ('resolved', 'Resolved')
    ], string="Ticket Status", default='pending', tracking=True)

    issue_description = fields.Text(string="Issue Description", required=True, readonly=True)
    resolution_remarks = fields.Text(string="Resolution Remarks", tracking=True)

    deadline = fields.Datetime(string="SLA Deadline (24 Hrs)", readonly=True, tracking=True)
    reopen_count = fields.Integer(string="Times Reopened", default=0, readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        # Dynamically inject the sequence if it doesn't exist in the database
        seq = self.env['ir.sequence'].search([('code', '=', 'pet.escalation.ticket')], limit=1)
        if not seq:
            seq = self.env['ir.sequence'].sudo().create({
                'name': 'PET Escalation Ticket',
                'code': 'pet.escalation.ticket',
                'prefix': 'TKT-',
                'padding': 5,
            })

        for vals in vals_list:
            if vals.get('ticket_sequence', 'New') == 'New':
                vals['ticket_sequence'] = seq.next_by_id()
            vals['deadline'] = fields.Datetime.now() + timedelta(hours=24)

        return super().create(vals_list)

    def action_resolve(self):
        """ Responsible agent resolves the ticket """
        for rec in self:
            if not rec.resolution_remarks:
                raise ValidationError("You must provide Resolution Remarks before closing this ticket.")
            rec.status = 'resolved'

            activities = self.env['mail.activity'].search(
                [('res_model', '=', 'pet.escalation.ticket'), ('res_id', '=', rec.id)])
            activities.action_done()

            # Send an actual notification, not a hidden note
            rec.message_post(
                body=f"Ticket marked as RESOLVED by {self.env.user.name}.<br/><b>Resolution Details:</b> {rec.resolution_remarks}",
                partner_ids=[rec.pet_agent_id.partner_id.id],
                message_type="comment",
                subtype_xmlid="mail.mt_comment"
            )

    def action_reopen(self):
        """ PET Team rejects resolution and bounces it back to assigned agent """
        for rec in self:
            rec.status = 'pending'
            rec.reopen_count += 1
            rec.deadline = fields.Datetime.now() + timedelta(hours=24)
            rec.resolution_remarks = False

            rec.message_post(body=f"Ticket REOPENED by {self.env.user.name}. SLA reset to 24 Hours.")

            rec.activity_schedule(
                activity_type_id=self.env.ref('mail.mail_activity_data_todo').id,
                user_id=rec.assigned_bm_id.id,
                note='<strong>Ticket Reopened:</strong> Patient issue unresolved.',
                summary='Ticket Reopened'
            )

    @api.model
    def _cron_check_sla(self):
        """ Processes SLA breaches natively without invoking N+1 chatter tracking. """
        now = fields.Datetime.now()
        overdue_tickets = self.search([('status', '=', 'pending'), ('deadline', '<', now)])
        if overdue_tickets:
            overdue_tickets.write({'status': 'overdue'})

    @api.model
    def _cron_end_of_day_summary(self):
        pending_count = self.search_count([('status', 'in', ['pending', 'overdue'])])
        if pending_count > 0:
            import logging
            _logger = logging.getLogger(__name__)
            _logger.info(f"END OF DAY TICKET REPORT: There are {pending_count} unresolved escalations.")


# =========================================================================
# DYNAMIC CALL REASONS MATRIX
# =========================================================================
class PETReasonCategory(models.Model):
    _name = 'pet.reason.category'
    _description = 'PET Reason Category'

    name = fields.Char(string="Category Name", required=True)
    active = fields.Boolean(default=True)


class PETReason(models.Model):
    _name = 'pet.reason'
    _description = 'PET Reason'

    category_id = fields.Many2one('pet.reason.category', string="Category", required=True, ondelete='cascade')
    name = fields.Char(string="Reason Name", required=True)
    active = fields.Boolean(default=True)

# =========================================================================
# THE DIARY SNAPSHOT WIZARD
# =========================================================================
class PETFollowupLine(models.Model):
    _name = 'pet.followup.line'
    _description = 'PET Follow-up Snapshot'
    _order = 'contact_date desc, id desc'

    _sql_constraints = [
        ('check_line_pain_walking', 'CHECK(pain_walking_score >= 0 AND pain_walking_score <= 10)',
         "Pain score must be between 0 and 10."),
        ('check_line_pain_resting', 'CHECK(pain_resting_score >= 0 AND pain_resting_score <= 10)',
         "Pain score must be between 0 and 10."),
        ('check_line_satisfaction', 'CHECK(satisfaction_score >= 0 AND satisfaction_score <= 10)',
         "Satisfaction score must be between 0 and 10."),
        ('check_line_discount_range', 'CHECK(discount_offered >= 0 AND discount_offered <= 100)',
         "Discount percentage must be between 0 and 100.")
    ]

    pet_record_id = fields.Many2one('pet.record', string="PET Master Record", required=True, ondelete='cascade')
    is_locked = fields.Boolean(compute='_compute_is_locked')

    contact_date = fields.Date(string="Date of Contact", default=fields.Date.context_today, required=True)
    user_id = fields.Many2one('res.users', string="Advisor", default=lambda self: self.env.user, readonly=True)

    call_status = fields.Selection([
        ('connected', 'Call Connected'),
        ('not_connected', 'Not Connected'),
        ('call_back', 'Call-Back'),
        ('wrong_number', 'Wrong Number'),
        ('switched_off', 'Switched Off'),
        ('ringing', 'Ringing'),
        ('voicemail', 'Voicemail'),
        ('out_of_service', 'Number Out of Service')
    ], string="Call Status", default='connected', required=True)

    demo_session_interest = fields.Selection([
        ('yes', 'Yes'),
        ('no', 'No'),
        ('na', 'N/A')
    ], string="Interested for Demo Session", default='na', required=True)

    will_visit_clinic = fields.Selection([
        ('yes', 'Yes'),
        ('no', 'No'),
        ('na', 'N/A')
    ], string="Will Visit the Clinic", default='na', required=True)

    visit_date = fields.Date(string="Date of Visit")
    visit_time = fields.Selection(CLINIC_TIME_SLOTS, string="Time of Visit")

    @api.onchange('will_visit_clinic')
    def _onchange_will_visit_clinic(self):
        if self.will_visit_clinic != 'yes':
            self.visit_date = False
            self.visit_time = False

        # 4. Mandatory validation & past date guardrail
    @api.constrains('will_visit_clinic', 'visit_date', 'visit_time')
    def _check_visit_details(self):
        today = fields.Date.context_today(self)
        for rec in self:
            if rec.will_visit_clinic == 'yes':
                if not rec.visit_date:
                    raise ValidationError("Please select the Date of Visit.")
                if rec.visit_date < today:
                    raise ValidationError("The Date of Visit cannot be in the past.")
                if not rec.visit_time:
                    raise ValidationError("Please select the Time of Visit.")

    def init(self):
        super().init()
        self.env.cr.execute("""
            UPDATE pet_followup_line 
            SET call_status = CASE 
                WHEN not_connected = TRUE THEN 'not_connected'
                ELSE 'connected'
            END
            WHERE call_status IS NULL;
        """)
        # Backfill N/A for all older follow-up lines
        self.env.cr.execute("""
            UPDATE pet_followup_line 
            SET demo_session_interest = 'na' 
            WHERE demo_session_interest IS NULL;
        """)
        self.env.cr.execute("""
            UPDATE pet_followup_line 
            SET will_visit_clinic = 'na' 
            WHERE will_visit_clinic IS NULL;
        """)


    # Dynamic Relational Reasons
    primary_category_id = fields.Many2one('pet.reason.category', string="Primary Reason Category")
    primary_reason_id = fields.Many2one('pet.reason', string="Primary Reason",
                                        domain="[('category_id', '=', primary_category_id)]")
    secondary_category_id = fields.Many2one('pet.reason.category', string="Secondary Reason Category")
    secondary_reason_id = fields.Many2one('pet.reason', string="Secondary Reason",
                                          domain="[('category_id', '=', secondary_category_id)]")

    role_complaint_against = fields.Selection([
        ('admin', 'Admin'),
        ('bm', 'BM'),
        ('cs', 'CS'),
        ('rs', 'RS'),
        ('therapist', 'Therapist'),
        ('none', 'None')
    ], string="Role (Complaint Against)", default='none')

    additional_comments = fields.Text(string="Additional Comments")

    # PRESERVED LEGACY FIELDS (Removed required=True to preserve historical data safely)
    # PRESERVED LEGACY FIELDS (Kept selection tuples intact so ORM registry loads safely)
    not_connected = fields.Boolean(string="Not Connected (Legacy)")
    call_tagging = fields.Selection([
        ('refund', 'Refund'),
        ('staff_behaviour', 'Staff Behaviour'),
        ('infrastructure', 'Infrastructure'),
        ('amount_discrepancy', 'Amount Discrepancy'),
        ('emi_issue', 'EMI Issue'),
        ('odoo_update_missing', 'Odoo Update Missing'),
        ('improper_consultation', 'Improper Consultation'),
        ('wrong_commitments', 'Wrong Commitments'),
        ('completed_treatment', 'completed treatment'),
        ('not_happy', 'not happy with treatment'),
        ('no_relief', 'no relief'),
        ('not_interested', 'not interested'),
        ('out_of_station', 'Out of Station'),
        ('call_back', 'Call Back'),
        ('satisfied', 'Satisfied with treatment'),
        ('will_extend', 'Will Extend'),
        ('no_complaint', 'No Complaint'),
    ], string='Call Tagging (Legacy)', required=False)

    other_call_tagging = fields.Selection([
        ('refund', 'Refund'),
        ('staff_behaviour', 'Staff Behaviour'),
        ('infrastructure', 'Infrastructure'),
        ('amount_discrepancy', 'Amount Discrepancy'),
        ('emi_issue', 'EMI Issue'),
        ('odoo_update_missing', 'Odoo Update Missing'),
        ('improper_consultation', 'Improper Consultation'),
        ('wrong_commitments', 'Wrong Commitments'),
        ('completed_treatment', 'completed treatment'),
        ('not_happy', 'not happy with treatment'),
        ('no_relief', 'no relief'),
        ('not_interested', 'not interested'),
        ('out_of_station', 'Out of Station'),
        ('call_back', 'Call Back'),
        ('satisfied', 'Satisfied with treatment'),
        ('will_extend', 'Will Extend'),
    ], string='Other (Legacy)', required=False)

    def init(self):
        super().init()
        # Backfill call_status for older database records based on legacy not_connected boolean
        self.env.cr.execute("""
            UPDATE pet_followup_line 
            SET call_status = CASE 
                WHEN not_connected = TRUE THEN 'not_connected'
                ELSE 'connected'
            END
            WHERE call_status IS NULL;
        """)

    # Clear reasons when category changes to prevent orphan selections
    @api.onchange('primary_category_id')
    def _onchange_primary_category_id(self):
        if self.primary_reason_id and self.primary_reason_id.category_id != self.primary_category_id:
            self.primary_reason_id = False

    @api.onchange('primary_reason_id')
    def _onchange_primary_reason_id(self):
        if self.primary_reason_id:
            self.primary_category_id = self.primary_reason_id.category_id

    @api.onchange('secondary_category_id')
    def _onchange_secondary_category_id(self):
        if self.secondary_reason_id and self.secondary_reason_id.category_id != self.secondary_category_id:
            self.secondary_reason_id = False

    @api.onchange('secondary_reason_id')
    def _onchange_secondary_reason_id(self):
        if self.secondary_reason_id:
            self.secondary_category_id = self.secondary_reason_id.category_id

    start_date = fields.Date(related='pet_record_id.start_date', string="Start Date")
    last_visit_date = fields.Date(related='pet_record_id.last_visit_date', string="Last Visit Date")

    actual_next_followup_date = fields.Date(string="Actual Next Follow-up Date", required=True,
                                            default=fields.Date.context_today)

    suggested_followup_days = fields.Integer(string="Suggested Follow-up Days", compute="_compute_line_followup_logic",
                                             store=True)
    recommended_next_followup = fields.Date(string="Recommended Next Follow-up", compute="_compute_line_followup_logic",
                                            store=True)
    followup_overdue = fields.Integer(string="Follow-up Overdue (Days)", compute="_compute_line_metrics", store=True)
    priority = fields.Selection([('0', 'Low'), ('1', 'Medium'), ('2', 'High')], string="Priority",
                                compute="_compute_line_metrics", store=True)
    escalation_needed = fields.Selection([('no', 'No'), ('yes', 'Yes')], string="Escalation Needed",
                                         compute="_compute_line_metrics", store=True)
    task_status = fields.Selection(
        [('no_set', 'No follow-up set'), ('overdue', 'Overdue Follow-up'), ('today', 'Due Today'),
         ('on_track', 'On Track')],
        string="Task Status", compute="_compute_line_metrics", store=True)

    category_id = fields.Many2one('pet.category', string="Category")
    subcategory_id = fields.Many2one('pet.subcategory', string="Sub Category")
    patient_status = fields.Many2one('pet.patient.status', string="Treatment Status")
    outcome_status = fields.Selection(
        [('On Track', 'On Track'), ('Improving', 'Improving'), ('Plateau', 'Plateau'), ('Stopped', 'Stopped'),
         ('completed', 'Completed')],
        string="Outcome Status")
    reason_not_starting_stopping = fields.Text(string="Reason for Not Starting / Stopping")

    pain_walking_score = fields.Integer(string="Pain Walking (0-10)")
    pain_resting_score = fields.Integer(string="Pain Resting (0-10)")
    satisfaction_score = fields.Integer(string="Satisfaction (0-10)")
    mobility_status = fields.Selection(
        [('Severe Limitation', 'Severe'), ('Moderate Limitation', 'Moderate'), ('Mild Limitation', 'Mild'),
         ('Independent', 'Independent')],
        string="Mobility Status")
    therapy_kit_status = fields.Selection([('yes', 'Yes'), ('no', 'No'), ('maybe', 'Maybe')], string="Home Therapy Kit")

    discount_offered = fields.Float(string="Discount Offered (%)")

    # UNIFIED DEPARTMENTS ESCALATION CHECKBOXES
    escalate_to_bm = fields.Boolean(string="Escalate to BM")
    escalate_to_cs = fields.Boolean(string="Escalate to CS")
    escalate_to_admin = fields.Boolean(string="Escalate to Admin")
    escalate_to_rs = fields.Boolean(string="Escalate to RS")
    escalate_to_therapist = fields.Boolean(string="Escalate to Therapist")

    escalation_description = fields.Text(string="Issue Description")

    referral_given = fields.Boolean(string="Referral Given")
    review_given = fields.Boolean(string="Review Given")
    referral_name = fields.Char(string="Referral Name")
    referral_contact = fields.Char(string="Referral Number")
    review_link = fields.Char(string="Review Link/Details")

    action_taken = fields.Text(string="Action Taken")
    remarks = fields.Text(string="Remarks")

    def _compute_is_locked(self):
        for rec in self:
            rec.is_locked = bool(rec.id)

    @api.depends('contact_date', 'actual_next_followup_date', 'subcategory_id', 'category_id', 'pain_walking_score',
                 'pain_resting_score', 'satisfaction_score', 'remarks')
    def _compute_line_metrics(self):
        today = fields.Date.context_today(self)
        for rec in self:
            overdue = max(0, (today - rec.actual_next_followup_date).days) if rec.actual_next_followup_date else 0
            rec.followup_overdue = overdue

            sub_name = (rec.subcategory_id.name or "").strip().lower()
            cat_name = (rec.category_id.name or "").strip().lower()
            max_pain = max(rec.pain_walking_score or 0, rec.pain_resting_score or 0)

            if sub_name == "drop-risk" or overdue >= 3 or max_pain >= 8:
                rec.priority = '2'
            elif sub_name == "irregular" or overdue >= 1 or max_pain >= 6 or cat_name == "drop-off":
                rec.priority = '1'
            else:
                rec.priority = '0'

            rem = (rec.remarks or "").strip().lower()
            if (rec.priority == '2' or (
                    cat_name == 'completed' and (rec.satisfaction_score or 0) < 7) or rem == 'lost trust'):
                rec.escalation_needed = 'yes'
            else:
                rec.escalation_needed = 'no'

            if not rec.actual_next_followup_date:
                rec.task_status = 'no_set'
            elif overdue > 0:
                rec.task_status = 'overdue'
            elif rec.actual_next_followup_date == today:
                rec.task_status = 'today'
            else:
                rec.task_status = 'on_track'

    @api.depends('category_id', 'subcategory_id', 'contact_date')
    def _compute_line_followup_logic(self):
        for rec in self:
            days = 0
            cat = (rec.category_id.name or "").strip().lower()
            sub_cat = (rec.subcategory_id.name or "").strip().lower()

            if cat == 'active':
                days = 2 if sub_cat == 'irregular' else 7
            elif cat == 'drop-off':
                days = 1 if sub_cat == 'drop-risk' else 3
            elif cat in ['not enrolled', 'not started']:
                days = 1 if sub_cat == 'hot' else (2 if sub_cat == 'warm' else (7 if sub_cat == 'cold' else 3))
            elif cat == 'completed':
                days = 7 if sub_cat == 'unsatisfied' else 30
            else:
                days = 0

            rec.suggested_followup_days = days
            rec.recommended_next_followup = rec.contact_date + timedelta(
                days=days) if rec.contact_date and days > 0 else False

    def action_save_log(self):
        self.ensure_one()
        return {'type': 'ir.actions.act_window_close'}

    @api.onchange('category_id')
    def _onchange_category_id(self):
        """Clears subcategory and status when category changes"""
        self.subcategory_id = False
        self.patient_status = False

    @api.onchange('subcategory_id')
    def _onchange_subcategory_id(self):
        """Clears status when subcategory changes to prevent mismatches"""
        self.patient_status = False

    @tools.ormcache()
    def _get_clinic_field_name(self):
        """ Caches the field name so it only evaluates once per server boot """
        UserObj = self.env['res.users']
        for fname, field in UserObj._fields.items():
            if field.type in ['many2one', 'many2many'] and field.comodel_name == 'clinic.clinic':
                return fname
        return False

    def _discover_and_route_fallback(self, clinic_id):
        """ Defensive Discovery Engine: uses cached schema to locate
            how local users are assigned to clinic branches without tracebacks. """
        clinic_field = self._get_clinic_field_name()

        if clinic_field and clinic_id:
            UserObj = self.env['res.users']
            is_m2m = UserObj._fields[clinic_field].type == 'many2many'
            match_domain = [(clinic_field, 'in', [clinic_id.id] if is_m2m else clinic_id.id)]

            local_user = UserObj.search(match_domain, limit=1)
            if local_user:
                return local_user.id

        return self.env.user.id

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        for rec in records:
            if rec.pet_record_id:
                # Always log the attempt date and next scheduled follow-up
                update_vals = {
                    'last_attempt_date': rec.contact_date,
                    'actual_next_followup_date': rec.actual_next_followup_date,
                    'action_taken': rec.action_taken,
                    'remarks': rec.remarks,
                    'demo_session_interest': rec.demo_session_interest,
                    'will_visit_clinic': rec.will_visit_clinic,
                    'visit_date': rec.visit_date,
                }

                # Update clinical parameters & true last_contact_date ONLY if connected
                if rec.call_status == 'connected':
                    update_vals.update({
                        'last_contact_date': rec.contact_date,
                        'category_id': rec.category_id.id if rec.category_id else False,
                        'subcategory_id': rec.subcategory_id.id if rec.subcategory_id else False,
                        'patient_status': rec.patient_status.id if rec.patient_status else False,
                        'outcome_status': rec.outcome_status,
                        'reason_not_starting_stopping': rec.reason_not_starting_stopping,
                        'pain_walking_score': rec.pain_walking_score,
                        'pain_resting_score': rec.pain_resting_score,
                        'satisfaction_score': rec.satisfaction_score,
                        'mobility_status': rec.mobility_status,
                        'therapy_kit_status': rec.therapy_kit_status,
                        'discount_offered': rec.discount_offered,
                        'referral_given': rec.referral_given,
                        'review_given': rec.review_given,
                        'referral_name': rec.referral_name,
                        'referral_contact': rec.referral_contact,
                        'review_link': rec.review_link,
                        'demo_session_interest': rec.demo_session_interest,
                        'will_visit_clinic': rec.will_visit_clinic,
                        'visit_date': rec.visit_date,
                        'visit_time': rec.visit_time,
                    })
                rec.pet_record_id.write(update_vals)

                # DYNAMIC TICKETING: Trigger ticket if a complaint role is selected
                if rec.call_status == 'connected' and rec.role_complaint_against and rec.role_complaint_against != 'none':
                    latest_bm_log = self.env['bm.followup.log'].search(
                        [('patient_id', '=', rec.pet_record_id.patient_id.id)], order='timestamp desc', limit=1)

                    t_type = rec.role_complaint_against
                    assigned_target_id = latest_bm_log.user_id.id if (
                                t_type == 'bm' and latest_bm_log and latest_bm_log.user_id) else self._discover_and_route_fallback(
                        rec.pet_record_id.clinic_id)
                    issue_msg = rec.additional_comments or f"Complaint logged against {t_type.upper()} role."

                    new_ticket = self.env['pet.escalation.ticket'].create({
                        'patient_id': rec.pet_record_id.patient_id.id,
                        'pet_record_id': rec.pet_record_id.id,
                        'bm_log_id': latest_bm_log.id if latest_bm_log else False,
                        'ticket_type': t_type,
                        'pet_agent_id': rec.user_id.id,
                        'assigned_bm_id': assigned_target_id,
                        'issue_description': issue_msg,
                    })

                    activity_type_id = self.env.ref('mail.mail_activity_data_todo').id
                    new_ticket.activity_schedule(
                        activity_type_id=activity_type_id,
                        user_id=new_ticket.assigned_bm_id.id,
                        note=f'<strong>New {t_type.upper()} Escalation:</strong> {issue_msg}',
                        summary=f'SLA Ticket Created: {new_ticket.ticket_sequence}'
                    )

        return records


# =========================================================================
# THE MASTER RECORD
# =========================================================================
class PETRecord(models.Model):
    _name = 'pet.record'
    _description = 'Patient Experience Tracker'
    _inherit = ['mail.thread', 'mail.activity.mixin']

    _sql_constraints = [
        ('check_rec_pain_walking', 'CHECK(pain_walking_score >= 0 AND pain_walking_score <= 10)',
         "The 'Pain While Walking' score must be between 0 and 10."),
        ('check_rec_pain_resting', 'CHECK(pain_resting_score >= 0 AND pain_resting_score <= 10)',
         "The 'Pain While Resting' score must be between 0 and 10."),
        ('check_rec_satisfaction', 'CHECK(satisfaction_score >= 0 AND satisfaction_score <= 10)',
         "The 'Satisfaction Score' must be between 0 and 10."),
        ('check_rec_discount_range', 'CHECK(discount_offered >= 0 AND discount_offered <= 100)',
         "Discount percentage must be between 0 and 100.")
    ]

    patient_id = fields.Many2one('clinic.patient', string="Patient", required=True, ondelete='cascade', tracking=True)
    patient_mrn = fields.Char(related="patient_id.mrn", string="MRN", readonly=True)
    clinic_id = fields.Many2one('clinic.clinic', string="Clinic Name", related="patient_id.clinic_id", store=True)
    advisor_id = fields.Many2one('res.users', string="Advisor Name", default=lambda self: self.env.user, tracking=True)
    phone_number = fields.Char(related="patient_id.phone", string="Phone Number", readonly=True)
    alternate_number = fields.Char(string='Alternate Phone Number', tracking=True)

    latest_bm_offer_price = fields.Float(string="Latest Quoted Price", compute="_compute_bm_offer")
    latest_bm_therapies = fields.Integer(string="Quoted Therapies", compute="_compute_bm_offer")

    start_date = fields.Date(string="Start Date", tracking=True)
    last_visit_date = fields.Date(string="Last Visit Date", tracking=True)
    suggested_followup_days = fields.Integer(string="Suggested Follow-up Days", compute="_compute_followup_logic",
                                             store=True, readonly=True)
    recommended_next_followup = fields.Date(string="Recommended Next Follow-up", compute="_compute_followup_logic",
                                            store=True, readonly=True)

    followup_line_ids = fields.One2many('pet.followup.line', 'pet_record_id', string="Follow-up History")
    ticket_ids = fields.One2many('pet.escalation.ticket', 'pet_record_id', string="Escalation Tickets")

    last_contact_date = fields.Date(string="Last Contact Date", tracking=True)
    actual_next_followup_date = fields.Date(string="Actual Next Follow-up Date", tracking=True)

    category_id = fields.Many2one('pet.category', string="Category", tracking=True)
    subcategory_id = fields.Many2one('pet.subcategory', string="Sub Category",
                                     domain="[('category_id', '=', category_id)]", tracking=True)
    patient_status = fields.Many2one('pet.patient.status', string="Current Treatment Status", tracking=True)
    outcome_status = fields.Selection(
        [('On Track', 'On Track'), ('Improving', 'Improving'), ('Plateau', 'Plateau'), ('Stopped', 'Stopped'),
         ('completed', 'Completed')],
        string="Outcome Status", tracking=True)
    reason_not_starting_stopping = fields.Text(string="Reason for Not Starting / Stopping", tracking=True)

    pain_walking_score = fields.Integer(string="Pain While Walking (0-10)", tracking=True)
    pain_resting_score = fields.Integer(string="Pain Resting (0-10)", tracking=True)
    satisfaction_score = fields.Integer(string="Satisfaction Score (0-10)", tracking=True)
    mobility_status = fields.Selection(
        [('Severe Limitation', 'Severe'), ('Moderate Limitation', 'Moderate'), ('Mild Limitation', 'Mild'),
         ('Independent', 'Independent')],
        string="Mobility Status", tracking=True)
    therapy_kit_status = fields.Selection([('yes', 'Yes'), ('no', 'No'), ('maybe', 'Maybe')], string="Home Therapy Kit",
                                          tracking=True)

    discount_offered = fields.Float(string="Discount Offered (%)", tracking=True)

    referral_given = fields.Boolean(string="Referral Given", tracking=True)
    review_given = fields.Boolean(string="Review Given", tracking=True)
    referral_name = fields.Char(string="Referral Name", tracking=True)
    referral_contact = fields.Char(string="Referral Number", tracking=True)
    review_link = fields.Char(string="Review Link/Details", tracking=True)

    action_taken = fields.Text(string="Action Taken", tracking=True)
    remarks = fields.Text(string="Remarks", tracking=True)

    allowed_status_ids = fields.Many2many('pet.patient.status', compute='_compute_allowed_statuses', store=False)
    days_since_last_contact = fields.Integer(string="Days Since Last Contact", compute="_compute_all_metrics",
                                             store=True, readonly=True, compute_sudo=True)
    followup_overdue = fields.Integer(string="Follow-up Overdue (Days)", compute="_compute_all_metrics", store=True,
                                      readonly=True, compute_sudo=True)
    priority = fields.Selection([('0', 'Low'), ('1', 'Medium'), ('2', 'High')], string="Priority",
                                compute="_compute_all_metrics", store=True, readonly=True, compute_sudo=True)
    escalation_needed = fields.Selection([('no', 'No'), ('yes', 'Yes')], string="Escalation Needed",
                                         compute="_compute_all_metrics", store=True, readonly=True, compute_sudo=True)
    task_status = fields.Selection(
        [('no_set', 'No follow-up set'), ('overdue', 'Overdue Follow-up'), ('today', 'Due Today'),
         ('on_track', 'On Track')],
        string="Task Status", compute="_compute_all_metrics", store=True, readonly=True, compute_sudo=True)

    last_attempt_date = fields.Date(string="Last Call Attempt Date", tracking=True)

    demo_session_interest = fields.Selection([
        ('yes', 'Yes'),
        ('no', 'No'),
        ('na', 'N/A')
    ], string="Interested for Demo Session", default='na', tracking=True)

    will_visit_clinic = fields.Selection([
        ('yes', 'Yes'),
        ('no', 'No'),
        ('na', 'N/A')
    ], string="Will Visit the Clinic", default='na', tracking=True)
    visit_date = fields.Date(string="Date of Visit", tracking=True)
    visit_time = fields.Selection(CLINIC_TIME_SLOTS, string="Time of Visit", tracking=True)

    def init(self):
        self.env.cr.execute(
            """UPDATE pet_record SET escalation_needed = CASE WHEN escalation_needed = 'True' THEN 'yes' ELSE 'no' END WHERE escalation_needed NOT IN ('yes', 'no') OR escalation_needed IS NULL""")
        self.env.cr.execute("UPDATE pet_record SET priority = '2' WHERE priority = '3'")
        self.env.cr.execute(
            """UPDATE pet_record SET task_status = 'on_track' WHERE task_status NOT IN ('no_set', 'overdue', 'today', 'on_track')""")
        # Backfill N/A for all existing master records
        self.env.cr.execute("""
                UPDATE pet_record 
                SET demo_session_interest = 'na' 
                WHERE demo_session_interest IS NULL;
            """)
        self.env.cr.execute("""
                UPDATE pet_record 
                SET will_visit_clinic = 'na' 
                WHERE will_visit_clinic IS NULL;
            """)

    def action_create_followup(self):
        return {
            'type': 'ir.actions.act_window',
            'name': 'Log Follow-up',
            'res_model': 'pet.followup.line',
            'view_mode': 'form',
            'context': {
                'default_pet_record_id': self.id,
                'default_contact_date': fields.Date.context_today(self),
                'default_actual_next_followup_date': fields.Date.context_today(self),
                'default_category_id': self.category_id.id,
                'default_subcategory_id': self.subcategory_id.id,
                'default_patient_status': self.patient_status.id,
                'default_outcome_status': self.outcome_status,
                'default_reason_not_starting_stopping': self.reason_not_starting_stopping,
                'default_pain_walking_score': self.pain_walking_score,
                'default_pain_resting_score': self.pain_resting_score,
                'default_satisfaction_score': self.satisfaction_score,
                'default_mobility_status': self.mobility_status,
                'default_therapy_kit_status': self.therapy_kit_status,
                'default_discount_offered': self.discount_offered,
                'default_demo_session_interest': self.demo_session_interest or 'na',
                'default_will_visit_clinic': self.will_visit_clinic or 'na',
                'default_visit_date': self.visit_date,
                'default_visit_time': self.visit_time
            },
            'target': 'new',
        }

    def _compute_bm_offer(self):
        for rec in self:
            latest_bm_log = self.env['bm.followup.log'].search([('patient_id', '=', rec.patient_id.id)],
                                                               order='timestamp desc', limit=1)
            rec.latest_bm_offer_price = latest_bm_log.offered_price if latest_bm_log else 0.0
            rec.latest_bm_therapies = latest_bm_log.total_therapies_included if latest_bm_log else 0


    @api.depends('category_id', 'subcategory_id')
    def _compute_allowed_statuses(self):
        for rec in self:
            cat = (rec.category_id.name or "").strip().lower()
            allowed_names = []

            if not cat:
                allowed_names = ['Continue Treatment', 'Planning to Stop', 'Stopped', 'Not Enrolled', 'Completed',
                                 'Maintenance']
            elif cat == 'active':
                allowed_names = ['Continue Treatment']
            elif cat == 'drop-off':
                allowed_names = ['Planning to Stop', 'Stopped']
            elif cat in ['not enrolled', 'not started']:
                allowed_names = ['Not Started']
            elif cat == 'completed':
                allowed_names = ['Completed', 'Maintenance']

            if allowed_names:
                statuses = self.env['pet.patient.status'].search([('name', 'in', allowed_names)])
                rec.allowed_status_ids = statuses.ids
            else:
                rec.allowed_status_ids = False

    @api.onchange('category_id')
    def _onchange_category_id(self):
        """Clears subcategory and status when category changes"""
        self.subcategory_id = False
        self.patient_status = False

    @api.onchange('subcategory_id')
    def _onchange_subcategory_id(self):
        """Clears status when subcategory changes to prevent mismatches"""
        self.patient_status = False

    @api.depends('last_contact_date', 'actual_next_followup_date', 'subcategory_id', 'category_id',
                 'pain_walking_score', 'pain_resting_score', 'satisfaction_score', 'remarks')
    def _compute_all_metrics(self):
        today = fields.Date.today()
        for rec in self:
            rec.days_since_last_contact = (today - rec.last_contact_date).days if rec.last_contact_date else 0
            overdue = max(0, (today - rec.actual_next_followup_date).days) if rec.actual_next_followup_date else 0
            rec.followup_overdue = overdue

            sub_name = (rec.subcategory_id.name or "").strip().lower()
            cat_name = (rec.category_id.name or "").strip().lower()
            max_pain = max(rec.pain_walking_score, rec.pain_resting_score)

            if sub_name == "drop-risk" or overdue >= 3 or max_pain >= 8:
                rec.priority = '2'
            elif sub_name == "irregular" or overdue >= 1 or max_pain >= 6 or cat_name == "drop-off":
                rec.priority = '1'
            else:
                rec.priority = '0'

            rem = (rec.remarks or "").strip().lower()
            if (rec.priority == '2' or (cat_name == 'completed' and rec.satisfaction_score < 7) or rem == 'lost trust'):
                rec.escalation_needed = 'yes'
            else:
                rec.escalation_needed = 'no'

            if not rec.actual_next_followup_date:
                rec.task_status = 'no_set'
            elif overdue > 0:
                rec.task_status = 'overdue'
            elif rec.actual_next_followup_date == today:
                rec.task_status = 'today'
            else:
                rec.task_status = 'on_track'

    @api.depends('category_id', 'subcategory_id', 'last_contact_date')
    def _compute_followup_logic(self):
        for rec in self:
            days = 0
            cat = (rec.category_id.name or "").strip().lower()
            sub_cat = (rec.subcategory_id.name or "").strip().lower()

            if cat == 'active':
                days = 2 if sub_cat == 'irregular' else 7
            elif cat == 'drop-off':
                days = 1 if sub_cat == 'drop-risk' else 3
            elif cat in ['not enrolled', 'not started']:
                days = 1 if sub_cat == 'hot' else (2 if sub_cat == 'warm' else (7 if sub_cat == 'cold' else 3))
            elif cat == 'completed':
                days = 7 if sub_cat == 'unsatisfied' else 30
            else:
                days = 0

            rec.suggested_followup_days = days
            rec.recommended_next_followup = rec.last_contact_date + timedelta(
                days=days) if rec.last_contact_date and days > 0 else False

    @api.onchange('patient_id')
    def _onchange_patient_id_dates(self):
        for rec in self:
            if rec.patient_id:
                rec.start_date = rec.patient_id.enroll_date
                last_session = self.env['patient.session'].search([('patient_id', '=', rec.patient_id.id)],
                                                                  order='session_date desc', limit=1)
                rec.last_visit_date = last_session.session_date if last_session and last_session.session_date else rec.patient_id.enroll_date
            else:
                rec.start_date = False
                rec.last_visit_date = False

    @api.model
    def _cron_update_daily_metrics(self):
        """ Memory-safe batch execution of daily metric updates using the Seek Method. """
        BATCH_SIZE = 500
        last_id = 0

        while True:
            # Fetch records efficiently using ID pagination
            records = self.search([
                ('actual_next_followup_date', '!=', False),
                ('id', '>', last_id)
            ], limit=BATCH_SIZE, order='id asc')

            if not records:
                break

            last_id = records[-1].id

            records._compute_all_metrics()
            records.action_sync_retroactive_todos()

            # Flush transactions to PostgreSQL and clear the ORM RAM cache
            self.env.flush_all()
            self.env.invalidate_all()

    def action_sync_retroactive_todos(self):
        """ Batch-optimized activity creation eliminating N+1 queries. """
        if not self:
            return

        # 1. Map existing activities in one query
        existing_activities = self.env['mail.activity'].search([
            ('res_model', '=', 'pet.record'),
            ('res_id', 'in', self.ids),
            ('summary', '=', 'Patient Follow-up Due')
        ])
        existing_res_ids = set(existing_activities.mapped('res_id'))

        records_needing_todo = self.filtered(lambda r: r.id not in existing_res_ids)
        if not records_needing_todo:
            return

        # 2. SQL DISTINCT ON to grab the exact latest advisor for the batch instantly
        self.env.cr.execute("""
                SELECT DISTINCT ON (pet_record_id) pet_record_id, user_id 
                FROM pet_followup_line 
                WHERE pet_record_id IN %s 
                ORDER BY pet_record_id, create_date DESC
            """, (tuple(records_needing_todo.ids),))

        last_log_user_map = dict(self.env.cr.fetchall())
        activity_type_id = self.env.ref('mail.mail_activity_data_todo').id
        model_id = self.env['ir.model']._get_id('pet.record')

        # 3. Memory construct and bulk insert
        activities_to_create = []
        for rec in records_needing_todo:
            target_date = rec.recommended_next_followup or rec.actual_next_followup_date
            if target_date:
                agent_id = last_log_user_map.get(rec.id) or rec.advisor_id.id
                activities_to_create.append({
                    'res_model_id': model_id,
                    'res_id': rec.id,
                    'activity_type_id': activity_type_id,
                    'user_id': agent_id,
                    'note': '<strong>Scheduled Follow-up:</strong> Retroactively synced follow-up task.',
                    'summary': 'Patient Follow-up Due',
                    'date_deadline': target_date,
                })

        if activities_to_create:
            self.env['mail.activity'].create(activities_to_create)


class BMFollowupLine(models.Model):
    _name = 'bm.followup.line'
    _description = 'BM Follow-up Line'
    _order = 'timestamp desc, id desc'

    bm_log_id = fields.Many2one('bm.followup.log', string="BM Log", required=True, ondelete='cascade')
    user_id = fields.Many2one('res.users', string="Advisor", default=lambda self: self.env.user, readonly=True)
    timestamp = fields.Datetime(string="Date & Time", default=fields.Datetime.now, required=True)
    action_taken = fields.Text(string="Action Taken", required=True)
    remarks = fields.Text(string="Remarks")

    @api.model_create_multi
    def create(self, vals_list):
        lines = super().create(vals_list)
        for line in lines:
            if line.bm_log_id:
                # Wrap the HTML in Markup and use %s to safely inject the user text
                msg = Markup(
                    "<ul><li><b>New Follow-up Details Added:</b></li>"
                    "<li><b>Action:</b> %s</li>"
                    "<li><b>Remarks:</b> %s</li></ul>"
                ) % (line.action_taken, line.remarks or 'None')

                line.bm_log_id.message_post(body=msg)
        return lines

    def write(self, vals):
        res = super().write(vals)
        for line in self:
            if 'action_taken' in vals or 'remarks' in vals:
                # Wrap the HTML in Markup and use %s to safely inject the user text
                msg = Markup(
                    "<ul><li><b>Follow-up Details Updated:</b></li>"
                    "<li><b>Action:</b> %s</li>"
                    "<li><b>Remarks:</b> %s</li></ul>"
                ) % (line.action_taken, line.remarks or 'None')

                line.bm_log_id.message_post(body=msg)
        return res

class BMFollowupLog(models.Model):
    _name = 'bm.followup.log'
    _description = 'BM Follow-up Log'
    _order = 'create_date desc'
    _inherit = ['mail.thread', 'mail.activity.mixin']


    patient_id = fields.Many2one('clinic.patient', string="Patient", required=True, ondelete='cascade', tracking=True)
    user_id = fields.Many2one('res.users', string="Advisor/BM", default=lambda self: self.env.user, readonly=True,
                              tracking=True)

    offered_price = fields.Float(string="Initial Offered Price", tracking=True)
    total_therapies_included = fields.Integer(string="Suggested Plan", tracking=True)

    total_lifetime_paid = fields.Float(
        string="Suggested Plan Price",
        tracking=True,
    )
    total_lifetime_therapies = fields.Integer(
        string="Plan Taken",
        tracking=True,
    )
    plan_taken_days_locked = fields.Boolean(compute="_compute_plan_taken_locks")
    plan_taken_value_locked = fields.Boolean(compute="_compute_plan_taken_locks")
    suggested_plan_locked = fields.Boolean(compute="_compute_plan_taken_locks")

    @api.depends("total_lifetime_therapies", "total_lifetime_paid", "total_therapies_included")
    def _compute_plan_taken_locks(self):
        for rec in self:
            orig = rec._origin
            rec.plan_taken_days_locked = bool(orig and (orig.total_lifetime_therapies or 0) > 0)
            rec.plan_taken_value_locked = bool(orig and (orig.total_lifetime_paid or 0.0) > 0.0)
            rec.suggested_plan_locked = bool(orig and (orig.total_therapies_included or 0) > 0)

    def write(self, vals):
        for rec in self:
            if "total_lifetime_therapies" in vals and (rec.total_lifetime_therapies or 0) > 0:
                if vals["total_lifetime_therapies"] != rec.total_lifetime_therapies:
                    raise UserError(_("Plan Taken is already set and cannot be changed."))
            if "total_lifetime_paid" in vals and (rec.total_lifetime_paid or 0.0) > 0.0:
                if vals["total_lifetime_paid"] != rec.total_lifetime_paid:
                    raise UserError(_("Suggested Plan Price is already set and cannot be changed."))
            if "total_therapies_included" in vals and (rec.total_therapies_included or 0) > 0:
                if vals["total_therapies_included"] != rec.total_therapies_included:
                    raise UserError(_("Suggested Plan is already set and cannot be changed."))
        return super().write(vals)

    paid_enrollment_count = fields.Integer(
        string="Paid Enrollments",
        compute="_compute_lifetime_booked_revenue",
    )
    paid_plans_badge = fields.Char(
        string="Paid Plans Badge",
        compute="_compute_lifetime_booked_revenue",
    )

    pet_agent_id = fields.Many2one('res.users', string="PET Agent (Revenue Tracker)", tracking=True)
    pet_discount_offered = fields.Float(string="PET Discount Applied (%)", tracking=True, readonly=True)
    final_agreed_price = fields.Float(string="Final Price (After Discount)", compute="_compute_final_price", store=True)

    ticket_ids = fields.One2many('pet.escalation.ticket', 'bm_log_id', string="Escalation Tickets")

    # NEW MULTI-LOGGING ENGINE
    followup_line_ids = fields.One2many('bm.followup.line', 'bm_log_id', string="Follow-up Details")

    # UNIFIED LOG DETAILS (Legacy remarks merged into action_taken)
    remarks = fields.Text(string="Legacy Remarks", tracking=True)
    action_taken = fields.Text(string="Log Details", required=False, tracking=True)

    timestamp = fields.Datetime(string="Timestamp", default=fields.Datetime.now, readonly=True, tracking=True)
    is_locked = fields.Boolean(string="Locked", compute="_compute_is_locked")

    # 1. ADD THIS NEW FIELD
    has_active_tickets = fields.Boolean(compute="_compute_has_active_tickets")

    # 2. ADD THIS NEW COMPUTE FUNCTION
    @api.depends('ticket_ids.status')
    def _compute_has_active_tickets(self):
        for rec in self:
            # Checks if any linked ticket is in a pending or overdue state
            rec.has_active_tickets = any(t.status in ['pending', 'overdue'] for t in rec.ticket_ids)

    @api.depends('patient_id')
    def _compute_lifetime_booked_revenue(self):
        Enrollment = self.env['patient.enrollment']
        for rec in self:
            if not rec.patient_id:
                rec.paid_enrollment_count = 0
                rec.paid_plans_badge = "0 Paid Plans"
                continue
            paid_enrs = Enrollment.search([
                ('patient_id', '=', rec.patient_id.id),
                ('payment_state', '=', 'paid'),
                ('active', '=', True),
            ])
            count = len(paid_enrs)
            rec.paid_enrollment_count = count
            rec.paid_plans_badge = f"{count} Paid Plan" if count == 1 else f"{count} Paid Plans"

    def init(self):
        super().init()
        self.env.cr.execute("""
            UPDATE bm_followup_log
            SET action_taken = CASE
                WHEN COALESCE(BTRIM(action_taken), '') = '' THEN BTRIM(remarks)
                WHEN POSITION(BTRIM(remarks) IN action_taken) > 0 THEN action_taken
                ELSE action_taken || E'\n\nRemarks: ' || BTRIM(remarks)
            END
            WHERE COALESCE(BTRIM(remarks), '') != '';
        """)

    @api.depends('offered_price', 'pet_discount_offered')
    def _compute_final_price(self):
        for rec in self:
            price = rec.offered_price or 0.0
            discount_percentage = rec.pet_discount_offered or 0.0
            rec.final_agreed_price = price - (price * (discount_percentage / 100.0))

    def action_back_to_patient(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Patient Profile',
            'res_model': 'clinic.patient',
            'view_mode': 'form',
            'res_id': self.patient_id.id,
            'target': 'current',
        }

    def _compute_is_locked(self):
        for rec in self:
            if rec.timestamp:
                rec.is_locked = (fields.Datetime.now() - rec.timestamp).total_seconds() > 86400
            else:
                rec.is_locked = False

    def action_archive(self):
        # 1. Check if the action was triggered from our locked-down dashboard
        if self.env.context.get('block_archive'):
            raise UserError("You cannot archive records directly from the Dashboard view.")

class PatientInherit(models.Model):
    _inherit = 'clinic.patient'

    pet_record_ids = fields.One2many('pet.record', 'patient_id', string="PET Records")
    pet_last_contact_date = fields.Date(string="PET Last Contact", compute="_compute_pet_dates", store=True)
    pet_next_followup = fields.Date(string="PET Next Follow-up", compute="_compute_pet_dates", store=True)

    @api.depends('pet_record_ids.last_contact_date', 'pet_record_ids.actual_next_followup_date')
    def _compute_pet_dates(self):
        for rec in self:
            latest_pet = self.env['pet.record'].search([('patient_id', '=', rec.id)], order='create_date desc', limit=1)
            rec.pet_last_contact_date = latest_pet.last_contact_date if latest_pet else False
            rec.pet_next_followup = latest_pet.actual_next_followup_date if latest_pet else False

    def action_open_pet_tracker(self):
        last_session = self.env['patient.session'].search([('patient_id', '=', self.id)], order='session_date desc',
                                                          limit=1)
        last_visit = last_session.session_date if last_session and last_session.session_date else self.enroll_date

        existing_records = self.env['pet.record'].search([('patient_id', '=', self.id)], order='create_date desc')

        # NEW OPTIMIZED BULK CODE:
        if len(existing_records) > 1:
            master_record = existing_records[0]
            duplicates = existing_records[1:]

            lines_to_create = []
            for dup in duplicates:
                lines_to_create.append({
                    'pet_record_id': master_record.id,
                    'contact_date': dup.last_contact_date or dup.create_date.date(),
                    'user_id': dup.advisor_id.id if dup.advisor_id else self.env.user.id,
                    'actual_next_followup_date': dup.actual_next_followup_date or fields.Date.context_today(self),
                    'recommended_next_followup': dup.recommended_next_followup,
                    'category_id': dup.category_id.id if dup.category_id else False,
                    'subcategory_id': dup.subcategory_id.id if dup.subcategory_id else False,
                    'patient_status': dup.patient_status.id if dup.patient_status else False,
                    'outcome_status': dup.outcome_status,
                    'reason_not_starting_stopping': dup.reason_not_starting_stopping,
                    'pain_walking_score': dup.pain_walking_score or 0,
                    'pain_resting_score': dup.pain_resting_score or 0,
                    'satisfaction_score': dup.satisfaction_score or 0,
                    'mobility_status': dup.mobility_status,
                    'therapy_kit_status': dup.therapy_kit_status,
                    'referral_given': dup.referral_given,
                    'review_given': dup.review_given,
                    'referral_name': dup.referral_name,
                    'referral_contact': dup.referral_contact,
                    'review_link': dup.review_link,
                    'action_taken': dup.action_taken or False,
                    'remarks': dup.remarks or False,
                })

            if lines_to_create:
                self.env['pet.followup.line'].create(lines_to_create)

            duplicates.unlink()
            existing_records = master_record

        if not existing_records:
            existing_records = self.env['pet.record'].create({
                'patient_id': self.id,
                'start_date': self.enroll_date,
                'last_visit_date': last_visit,
            })

        return {
            'type': 'ir.actions.act_window',
            'name': 'PET Tracker',
            'res_model': 'pet.record',
            'view_mode': 'form',
            'res_id': existing_records.id,
            'target': 'current',
        }

    def action_open_bm_followup(self):
        latest_log = self.env['bm.followup.log'].search([('patient_id', '=', self.id)], order='timestamp desc', limit=1)

        if latest_log:
            return {
                'type': 'ir.actions.act_window',
                'name': 'BM Follow-up Log',
                'res_model': 'bm.followup.log',
                'view_mode': 'form',
                'res_id': latest_log.id,
                'target': 'current',
            }
        else:
            return {
                'type': 'ir.actions.act_window',
                'name': 'New BM Follow-up',
                'res_model': 'bm.followup.log',
                'view_mode': 'form',
                'context': {
                    'default_patient_id': self.id,
                },
                'target': 'current',
            }

    @api.model_create_multi
    def create(self, vals_list):
        patients = super(PatientInherit, self).create(vals_list)
        activity_type_id = self.env.ref('mail.mail_activity_data_todo').id

        for patient in patients:
            # Safely evaluate the boolean
            is_existing_patient = patient.is_existing if hasattr(patient, 'is_existing') else False

            # PET record is created silently for ALL patients to preserve the database integrity
            pet_rec = self.env['pet.record'].create({
                'patient_id': patient.id,
                'start_date': patient.enroll_date or fields.Date.context_today(self),
                'last_visit_date': patient.enroll_date or fields.Date.context_today(self),
            })

            # AIRTIGHT GUARD RAIL: Only schedule tasks if this is a brand new patient
            if not is_existing_patient:
                patient.activity_schedule(
                    activity_type_id=activity_type_id,
                    user_id=self.env.user.id,
                    summary='  BM TASK: Log Initial Quote & Therapies',
                    note=f'Patient <b>{patient.name}</b> just registered. Please contact them and log the offered price.'
                )

                pet_rec.activity_schedule(
                    activity_type_id=activity_type_id,
                    user_id=self.env.user.id,
                    summary='  PET TASK: Initiate First Contact',
                    note=f'New Patient <b>{patient.name}</b> registered. Please initiate the follow-up conversion.'
                )

        return patients



    def action_open_consent(self):
        return super(PatientInherit, self).action_open_consent()

    def action_open_patient_xray(self):
        return super(PatientInherit, self).action_open_patient_xray()

class PatientEnrollmentLineBMValidation(models.Model):
    _inherit = 'patient.enrollment.line'

    @api.constrains('service_product_id', 'service_config_id')
    def _check_bm_followup_for_non_consultation(self):
        BMFollowup = self.env['bm.followup.log'].sudo()
        for rec in self:
            patient = rec.enrollment_id.patient_id
            if not patient or not rec.service_config_id:
                continue
            if rec.service_config_id.service_category == 'consultation':
                continue

            has_filled_bm_plan = BMFollowup.search_count([
                ('patient_id', '=', patient.id),
                ('total_therapies_included', '>', 0),
                ('total_lifetime_paid', '>', 0.0),
                ('total_lifetime_therapies', '>', 0),
            ]) > 0
            if has_filled_bm_plan:
                continue

            has_existing_non_consult = self.sudo().search_count([
                ('enrollment_id', '!=', rec.enrollment_id.id),
                ('enrollment_id.patient_id', '=', patient.id),
                ('service_config_id.service_category', '!=', 'consultation'),
                ('enrollment_id.payment_state', '=', 'paid'),
            ]) > 0

            if has_existing_non_consult:
                continue

            raise ValidationError(_(
                "Please fill PLAN SECTION under BM Followup for %s"
            ) % patient.display_name)
