from odoo import models, fields, api, _
from datetime import datetime, timedelta, date
from odoo.exceptions import UserError, ValidationError


class PatientSlottingDay(models.Model):
    _name = 'patient.slotting.day'
    _description = 'Slotting Day Option'
    _order = 'sequence, id'

    sequence = fields.Integer(default=10)
    code = fields.Char(required=True)
    name = fields.Char(required=True)

    _sql_constraints = [
        ('uniq_slotting_day_code', 'UNIQUE(code)', 'Slotting day code must be unique.'),
    ]

    def init(self):
        super().init()
        days = [
            (1, 'day_mon', 'Mon'),
            (2, 'day_tue', 'Tue'),
            (3, 'day_wed', 'Wed'),
            (4, 'day_thu', 'Thu'),
            (5, 'day_fri', 'Fri'),
            (6, 'day_sat', 'Sat'),
            (7, 'day_sun', 'Sun'),
        ]
        for seq, code, name in days:
            rec = self.search([('code', '=', code)], limit=1)
            if not rec:
                self.create({'sequence': seq, 'code': code, 'name': name})
            elif rec.name != name or rec.sequence != seq:
                rec.write({'sequence': seq, 'name': name})


class Enrollment(models.Model):
    _name = 'patient.enrollment'
    _description = 'Patient Enrollment'
    _inherit = ['mail.thread', 'mail.activity.mixin']

    patient_id = fields.Many2one('clinic.patient', string="Patient", required=True, readonly=True)
    doctor_id = fields.Many2one('res.users', string="BM", required=True, readonly=True, default=lambda self: self.env.user)
    enrollment_date = fields.Date(string="Enrollment Date", required=True, default=lambda self: self._ist_date(), tracking=True, index=True)
    daily_sheet_ref = fields.Integer(string="Daily Sheet Reference", tracking=True)
    total_amount = fields.Integer(string="Total Amount", compute="_compute_totals", store=True, tracking=True)
    therapy_amount = fields.Integer(string="Therapy Amount", tracking=True)
    first_cons_charges = fields.Integer(string="First Consultation Charges", tracking=True)
    therapy_medicine = fields.Integer(string="Therapy + Medicine", tracking=True)
    total_sessions = fields.Integer(string="Number of Therapy Sessions for which Patient has Enrolled", compute="_compute_totals", store=True, tracking=True)
    remaining_sessions = fields.Integer(string="Remaining Sessions", compute='_compute_remaining_sessions')
    used_sessions = fields.Integer(string="Number of Therapy Sessions Patient has already Completed", required=True, default=0, compute="_compute_totals", store=True, tracking=True)
    notes = fields.Char(string="Notes", tracking=True)
    enrollment_type = fields.Selection([
        ('clinic', 'Clinic'),
        ('home', 'Home'),
        ('self', 'Self'),
    ], string="Enrollment Type", required=True, tracking=True)
    state = fields.Selection([
        ('active', 'Active'),
        ('completed', 'Completed'),
    ], string="Status", default='active', tracking=True)
    pain_knee = fields.Boolean(string="Knee Therapy")
    pain_spine = fields.Boolean(string="Spine Therapy")
    pain_other = fields.Boolean(string="Other Therapy")
    pain_multi = fields.Boolean(string="Multi-Joint Therapy")
    enrolled_for = fields.Char(string="Enrolled For", compute="_compute_enrolled_for", store=True, tracking=True)
    @api.model
    def _default_slotting_day_ids(self):
        return self.env['patient.slotting.day'].search([])

    slotting_frequency = fields.Selection([
        ('everyday', 'Everyday'),
        ('weekly', 'Weekly'),
        ('monthly', 'Monthly'),
        ('yearly', 'Yearly'),
        # Legacy values kept so existing records don't break on upgrade
        ('once', 'Once a week'),
        ('twice', 'Twice a week'),
        ('thrice', 'Thrice a week'),
        ('once_month', 'Once a month'),
        ('twice_month', 'Twice a month'),
        ('thrice_month', 'Thrice a month'),
        ('custom', 'Custom'),
    ], string="Repeat", default='everyday', tracking=True)
    slotting_times = fields.Integer(
        string="Times",
        default=1,
        tracking=True,
        help="How many times per week, month, or year.",
    )
    slotting_dates = fields.Char(
        string="Selected Dates",
        tracking=True,
        help="Comma-separated day-of-month numbers (e.g. 5,15) for monthly mode or YYYY-MM-DD dates for custom mode.",
    )
    slotting_day_ids = fields.Many2many(
        'patient.slotting.day',
        'patient_enrollment_slotting_day_rel',
        'enrollment_id',
        'day_id',
        string="Days",
        default=_default_slotting_day_ids,
    )
    day_everyday = fields.Boolean(string="Everyday", default=True)
    day_mon = fields.Boolean(string="Mon", default=True)
    day_tue = fields.Boolean(string="Tue", default=True)
    day_wed = fields.Boolean(string="Wed", default=True)
    day_thu = fields.Boolean(string="Thu", default=True)
    day_fri = fields.Boolean(string="Fri", default=True)
    day_sat = fields.Boolean(string="Sat", default=True)
    day_sun = fields.Boolean(string="Sun", default=True)

    slotting_days = fields.Char(
        string="Slotting Days",
        compute="_compute_slotting_days",
        store=True,
        tracking=True,
    )

    line_ids = fields.One2many(
        'patient.enrollment.line',
        'enrollment_id',
        string="Enrollment Services"
    )
    payment_state = fields.Selection([
        ('draft', 'Draft'),
        ('bill_created', 'Bill Created'),
        ('paid', 'Paid'),
    ], default='draft', tracking=True, index=True)
    clinic_id = fields.Many2one(
        "clinic.clinic",
        string="Clinic",
        required=True,
        related="patient_id.clinic_id",
        index=True
    )
    payment_date = fields.Date()

    pos_order_id = fields.Many2one(
        "pos.order",
        string="POS Order"
    )
    active = fields.Boolean(default=True, index=True)

    @api.depends(
        'line_ids.total_amount',
        'line_ids.total_sessions',
        'line_ids.used_sessions'
    )
    def _compute_totals(self):

        for rec in self:
            rec.total_amount = sum(
                rec.line_ids.mapped('total_amount')
            )

            rec.total_sessions = sum(
                rec.line_ids.mapped('total_sessions')
            )

            rec.used_sessions = sum(
                rec.line_ids.mapped('used_sessions')
            )

    @api.depends('total_sessions', 'used_sessions')
    def _compute_remaining_sessions(self):
        for rec in self:
            new_remaining = rec.total_sessions - rec.used_sessions
            status_needs_update = False
            # Only update if value actually changed
            if rec.remaining_sessions != new_remaining:
                rec.remaining_sessions = new_remaining
                status_needs_update = False

            # Update state only if needed
            if new_remaining == 0 and rec.state != 'completed':
                rec.state = 'completed'
                status_needs_update = False
            elif new_remaining > 0 and rec.state != 'active':
                rec.state = 'active'
                status_needs_update = False

            if status_needs_update and rec.id:
                rec._update_patient_status()

    def _sync_day_booleans_from_tags(self):
        Day = self.env['patient.slotting.day']
        all_days = Day.search([])
        for rec in self:
            if rec.slotting_frequency == 'everyday':
                vals = {'day_everyday': True, **{f: True for f in self._DAY_FIELDS}}
                if len(rec.slotting_day_ids) != 7 and all_days:
                    vals['slotting_day_ids'] = [(6, 0, all_days.ids)]
            else:
                codes = set(rec.slotting_day_ids.mapped('code'))
                vals = {f: (f in codes) for f in self._DAY_FIELDS}
                vals['day_everyday'] = (len(codes) == 7)
            diff = {k: v for k, v in vals.items() if k == 'slotting_day_ids' or getattr(rec, k) != v}
            if diff:
                super(Enrollment, rec).write(diff)

    @api.model
    def create(self, vals):
        rec = super().create(vals)
        rec._sync_day_booleans_from_tags()

        rec._update_patient_status()

        if rec.patient_id:
            rec.patient_id._compute_active_enrollment_id()

        return rec

    def _update_patient_status(self):
        for rec in self:
            if not rec.patient_id:
                continue

            patient = rec.patient_id

            paid_enrollments = self.env['patient.enrollment'].search([
                ('patient_id', '=', patient.id),
                ('payment_state', '=', 'paid'),
                ('active', '=', True)
            ], order='enrollment_date desc, id desc')

            if not paid_enrollments:
                if patient.patient_status not in ['active', 'on_medicine', 'inactive']:
                    patient.patient_status = 'visit'
                continue

            has_active_therapy = False
            has_active_medicine = False
            today = fields.Date.today()

            last_session = self.env['patient.session'].search([
                ('patient_id', '=', patient.id),
                ('active', '=', True)
            ], order='session_date desc', limit=1)
            last_session_date = last_session.session_date if last_session else False

            for enr in paid_enrollments:
                therapy_lines = enr.line_ids.filtered(
                    lambda line: line.service_config_id
                    and line.service_config_id.service_category == 'therapy'
                )
                medicine_lines = enr.line_ids.filtered(
                    lambda line: line.service_config_id
                    and line.service_config_id.service_category == 'medicine'
                )

                if therapy_lines and enr.total_sessions > enr.used_sessions:
                    active_date = last_session_date or enr.enrollment_date
                    if active_date:
                        therapy_window = max(
                            therapy_lines.mapped('service_config_id.activity_window_days') or [0]
                        )
                        diff_days = (today - active_date).days
                        if therapy_window > 0 and diff_days <= therapy_window:
                            has_active_therapy = True

                if medicine_lines and enr.enrollment_date:
                    medicine_window = max(
                        medicine_lines.mapped('service_config_id.activity_window_days') or [0]
                    )
                    diff_days = (today - enr.enrollment_date).days
                    if medicine_window > 0 and diff_days < medicine_window:
                        has_active_medicine = True

            if has_active_therapy:
                patient.patient_status = 'active'
            elif has_active_medicine:
                patient.patient_status = 'on_medicine'
            else:
                latest_enr = paid_enrollments[0]
                latest_categories = set(
                    latest_enr.line_ids.filtered('service_config_id').mapped(
                        'service_config_id.service_category'
                    )
                )

                has_consultation = 'consultation' in latest_categories
                has_major_service = bool({'therapy', 'medicine'} & latest_categories)

                if has_consultation and not has_major_service:
                    past_major_enrollments = paid_enrollments.filtered(
                        lambda enrollment: any(
                            line.service_config_id
                            and line.service_config_id.service_category in ('therapy', 'medicine')
                            for line in enrollment.line_ids
                        )
                    )

                    if past_major_enrollments:
                        patient.patient_status = 'inactive'
                    else:
                        patient.patient_status = 'visit'
                else:
                    patient.patient_status = 'inactive'

    def write(self, vals):

        if vals.get('active') is False:
            for rec in self:
                if rec.payment_state == 'paid':
                    raise UserError(_('You cannot archive an enrollment that has already been paid.'))
        # 1. Create a bypass for autonomous system updates
        # If Odoo is ONLY trying to update these specific fields, let it pass.
        # Stored computed fields can be recomputed by Odoo when an Enrollment
        # Service Configuration is created/updated. Those are system updates and
        # must not be blocked by the paid/completed enrollment edit lock.
        allowed_system_fields = {
            'payment_state',
            'state',
            'active',
            'used_sessions',
            'remaining_sessions',
            'total_sessions',
            'total_amount',
        }

        # ONLY these user-editable fields may change after payment
        allowed_paid_slotting_fields = {
            'slotting_frequency',
            'slotting_day_ids',
            'day_everyday',
            'day_mon',
            'day_tue',
            'day_wed',
            'day_thu',
            'day_fri',
            'day_sat',
            'day_sun',
            'slotting_days',
            'slotting_dates',
            'slotting_times',
        }

        incoming_fields = set(vals.keys())

        is_system_update = bool(incoming_fields) and incoming_fields.issubset(
            allowed_system_fields
        )

        for rec in self:

            # Keep internal/system updates working
            if is_system_update:
                continue

            # --------------------------------------------------
            # PAID + COMPLETED
            # Nothing can be manually changed
            # --------------------------------------------------
            if (
                    rec.payment_state == 'paid'
                    and rec.state == 'completed'
            ):
                raise UserError(_(
                    'This enrollment is already paid and completed. '
                    'It cannot be modified.'
                ))

            # --------------------------------------------------
            # PAID + ACTIVE
            # Only Slotting Days can be changed
            # --------------------------------------------------
            if (
                    rec.payment_state == 'paid'
                    and rec.state == 'active'
            ):
                if incoming_fields.issubset(allowed_paid_slotting_fields):
                    continue

                raise UserError(_(
                    'This enrollment is already paid. '
                    'Only Slotting Days can be modified.'
                ))

            # --------------------------------------------------
            # DRAFT
            # Active OR Completed → allow normal editing
            # --------------------------------------------------
            # No restriction required here

        res = super(Enrollment, self).write(vals)

        if any(k in vals for k in ('slotting_frequency', 'slotting_day_ids')):
            self._sync_day_booleans_from_tags()

        for rec in self:

            if rec.patient_id:
                rec.patient_id._compute_active_enrollment_id()

            if any(key in vals for key in ['payment_state', 'state', 'used_sessions', 'active']):
                rec._update_patient_status()

        return res

    @api.depends('pain_knee', 'pain_spine', 'pain_other', 'pain_multi')
    def _compute_enrolled_for(self):
        for rec in self:
            selected = []
            if rec.pain_knee:
                selected.append("Knee Therapy")
            if rec.pain_spine:
                selected.append("Spine Therapy")
            if rec.pain_other:
                selected.append("Other Therapy")
            if rec.pain_multi:
                selected.append("Multi-Joint Therapy")
            rec.enrolled_for = ", ".join(selected)

    @api.depends(
        'slotting_frequency', 'slotting_dates',
        'day_everyday',
        'day_mon', 'day_tue', 'day_wed', 'day_thu',
        'day_fri', 'day_sat', 'day_sun'
    )
    def _compute_slotting_days(self):
        def _ord(n):
            return f"{n}{'th' if 11 <= n % 100 <= 13 else {1:'st', 2:'nd', 3:'rd'}.get(n % 10, 'th')}"

        for rec in self:
            if rec.slotting_frequency in ('weekly', 'monthly', 'yearly', 'once_month', 'twice_month', 'thrice_month', 'custom') and rec.slotting_dates:
                parts = [x.strip() for x in rec.slotting_dates.split(',') if x.strip()]
                if parts:
                    rec.slotting_days = ", ".join(parts)
                    continue
            if rec.slotting_frequency in ('once_month', 'twice_month', 'thrice_month'):
                nums = sorted({int(x) for x in (rec.slotting_dates or '').split(',') if x.strip().isdigit()})
                rec.slotting_days = (", ".join(_ord(n) for n in nums) + " of month") if nums else ""
                continue
            if rec.slotting_frequency == 'custom' and rec.slotting_dates:
                parts = [x.strip() for x in rec.slotting_dates.split(',') if x.strip()]
                if parts:
                    rec.slotting_days = ", ".join(parts)
                    continue
            if rec.day_everyday or rec.slotting_frequency == 'everyday':
                rec.slotting_days = "Everyday"
                continue

            selected_days = []
            if rec.day_mon:
                selected_days.append("Mon")
            if rec.day_tue:
                selected_days.append("Tue")
            if rec.day_wed:
                selected_days.append("Wed")
            if rec.day_thu:
                selected_days.append("Thu")
            if rec.day_fri:
                selected_days.append("Fri")
            if rec.day_sat:
                selected_days.append("Sat")
            if rec.day_sun:
                selected_days.append("Sun")

            rec.slotting_days = ", ".join(selected_days)

    _DAY_FIELDS = ('day_mon', 'day_tue', 'day_wed', 'day_thu', 'day_fri', 'day_sat', 'day_sun')

    @api.onchange('slotting_frequency')
    def _onchange_slotting_frequency(self):
        Day = self.env['patient.slotting.day']
        for rec in self:
            if rec.slotting_frequency == 'everyday':
                rec.day_everyday = True
                for fname in self._DAY_FIELDS:
                    setattr(rec, fname, True)
                rec.slotting_day_ids = Day.search([])
            else:
                was_all_seven = rec.day_everyday or len(rec.slotting_day_ids) == 7 or all(
                    getattr(rec, f) for f in self._DAY_FIELDS
                )
                rec.day_everyday = False
                if was_all_seven:
                    for fname in self._DAY_FIELDS:
                        setattr(rec, fname, False)
                    rec.slotting_day_ids = Day.browse()

    @api.onchange('slotting_day_ids')
    def _onchange_slotting_day_ids(self):
        for rec in self:
            codes = set(rec.slotting_day_ids.mapped('code'))
            for fname in self._DAY_FIELDS:
                setattr(rec, fname, fname in codes)
            rec.day_everyday = (len(codes) == 7)

    @api.onchange('day_everyday')
    def _onchange_day_everyday(self):
        Day = self.env['patient.slotting.day']
        for rec in self:
            if rec.day_everyday:
                rec.slotting_frequency = 'everyday'
                for fname in self._DAY_FIELDS:
                    setattr(rec, fname, True)
                rec.slotting_day_ids = Day.search([])
            elif rec.slotting_frequency == 'everyday':
                rec.slotting_frequency = 'custom'
                for fname in self._DAY_FIELDS:
                    setattr(rec, fname, False)
                rec.slotting_day_ids = Day.browse()

    @api.onchange(
        'day_mon', 'day_tue', 'day_wed', 'day_thu',
        'day_fri', 'day_sat', 'day_sun'
    )
    def _onchange_individual_slotting_days(self):
        Day = self.env['patient.slotting.day']
        for rec in self:
            active_codes = [f for f in self._DAY_FIELDS if getattr(rec, f)]
            rec.day_everyday = (len(active_codes) == 7)
            rec.slotting_day_ids = Day.search([('code', 'in', active_codes)])

    def init(self):
        super().init()
        self.env['patient.slotting.day'].init()
        self.env.cr.execute("""
            UPDATE patient_enrollment
            SET slotting_frequency = CASE
                WHEN day_everyday IS TRUE OR (
                    COALESCE(day_mon::int,0)+COALESCE(day_tue::int,0)+COALESCE(day_wed::int,0)+
                    COALESCE(day_thu::int,0)+COALESCE(day_fri::int,0)+COALESCE(day_sat::int,0)+COALESCE(day_sun::int,0)
                ) = 7 THEN 'everyday'
                WHEN (
                    COALESCE(day_mon::int,0)+COALESCE(day_tue::int,0)+COALESCE(day_wed::int,0)+
                    COALESCE(day_thu::int,0)+COALESCE(day_fri::int,0)+COALESCE(day_sat::int,0)+COALESCE(day_sun::int,0)
                ) = 1 THEN 'once'
                WHEN (
                    COALESCE(day_mon::int,0)+COALESCE(day_tue::int,0)+COALESCE(day_wed::int,0)+
                    COALESCE(day_thu::int,0)+COALESCE(day_fri::int,0)+COALESCE(day_sat::int,0)+COALESCE(day_sun::int,0)
                ) = 2 THEN 'twice'
                WHEN (
                    COALESCE(day_mon::int,0)+COALESCE(day_tue::int,0)+COALESCE(day_wed::int,0)+
                    COALESCE(day_thu::int,0)+COALESCE(day_fri::int,0)+COALESCE(day_sat::int,0)+COALESCE(day_sun::int,0)
                ) = 3 THEN 'thrice'
                ELSE 'custom'
            END
            WHERE slotting_frequency IS NULL;
        """)
        self.env.cr.execute("""
            INSERT INTO patient_enrollment_slotting_day_rel (enrollment_id, day_id)
            SELECT e.id, d.id
            FROM patient_enrollment e
            JOIN patient_slotting_day d ON (
                (d.code = 'day_mon' AND (e.day_mon IS TRUE OR e.day_everyday IS TRUE)) OR
                (d.code = 'day_tue' AND (e.day_tue IS TRUE OR e.day_everyday IS TRUE)) OR
                (d.code = 'day_wed' AND (e.day_wed IS TRUE OR e.day_everyday IS TRUE)) OR
                (d.code = 'day_thu' AND (e.day_thu IS TRUE OR e.day_everyday IS TRUE)) OR
                (d.code = 'day_fri' AND (e.day_fri IS TRUE OR e.day_everyday IS TRUE)) OR
                (d.code = 'day_sat' AND (e.day_sat IS TRUE OR e.day_everyday IS TRUE)) OR
                (d.code = 'day_sun' AND (e.day_sun IS TRUE OR e.day_everyday IS TRUE))
            )
            ON CONFLICT DO NOTHING;
        """)

    @api.constrains(
        'total_sessions',
        'slotting_frequency',
        'slotting_times',
        'slotting_dates',
        'slotting_day_ids',
        'day_everyday',
        'day_mon', 'day_tue', 'day_wed', 'day_thu',
        'day_fri', 'day_sat', 'day_sun'
    )
    def _check_slotting_days_required(self):
        for rec in self:
            if not rec.slotting_frequency:
                raise ValidationError(_("Please select a Repeat schedule."))
            if rec.total_sessions < 1:
                continue
            dates_list = [x.strip() for x in (rec.slotting_dates or '').split(',') if x.strip()]
            if dates_list and len(dates_list) > rec.total_sessions:
                raise ValidationError(
                    _("You can select at most %s date(s) because Total Sessions is %s.")
                    % (rec.total_sessions, rec.total_sessions)
                )
            if rec.slotting_frequency in ('weekly', 'monthly', 'yearly'):
                if (rec.slotting_times or 0) < 1:
                    raise ValidationError(_("Please enter at least 1 time per period."))
                if not dates_list:
                    raise ValidationError(_("Please select your session dates on the calendar."))
                continue

    def _check_slotting_days_required(self):
        weekly_counts = {'once': 1, 'twice': 2, 'thrice': 3}
        monthly_counts = {'once_month': 1, 'twice_month': 2, 'thrice_month': 3}
        for rec in self:
            if not rec.slotting_frequency:
                raise ValidationError(_("Please select a Repeat schedule."))
            if rec.total_sessions < 1:
                continue
            if rec.slotting_frequency in monthly_counts:
                nums = {int(x) for x in (rec.slotting_dates or '').split(',') if x.strip().isdigit()}
                expected = monthly_counts[rec.slotting_frequency]
                if len(nums) != expected:
                    label = dict(rec._fields['slotting_frequency'].selection).get(rec.slotting_frequency)
                    raise ValidationError(_("'%s' requires selecting exactly %s date(s) on the calendar.") % (label, expected))
                continue
            if rec.slotting_frequency == 'custom':
                dates_list = [x.strip() for x in (rec.slotting_dates or '').split(',') if x.strip()]
                selected_days = sum(1 for f in self._DAY_FIELDS if getattr(rec, f))
                if not dates_list and selected_days == 0:
                    raise ValidationError(_("Please select at least one date or day on the calendar."))
                continue
            selected_count = sum(1 for f in self._DAY_FIELDS if getattr(rec, f))
            if not rec.day_everyday and selected_count == 0:
                raise ValidationError(_("Please select at least one Slotting Day."))
            expected = weekly_counts.get(rec.slotting_frequency)
            if expected and selected_count != expected:
                label = dict(rec._fields['slotting_frequency'].selection).get(rec.slotting_frequency)
                raise ValidationError(_("'%s' requires selecting exactly %s day(s).") % (label, expected))

    # @api.constrains('used_sessions', 'total_sessions')
    # def _check_used_sessions(self):
    #     for rec in self:
    #         if rec.used_sessions > rec.total_sessions:
    #             raise ValidationError(_("Used Sessions cannot be greater than Total Sessions."))
    #
    @api.constrains('total_sessions')
    def _check_total_sessions_zero(self):
        for rec in self:
            if rec.total_sessions > 100:
                raise ValidationError(_("You can enter a maximum of 100 therapy sessions."))
    #
    # @api.constrains('total_amount')
    # def _check_total_amount_zero(self):
    #     for rec in self:
    #         if rec.total_amount == 0:
    #             raise ValidationError(_("Total Therapy Charges Cannot be 0."))

    @api.constrains('enrollment_date')
    def _check_enrollment_date(self):
        for record in self:
            today_ist = record._ist_date()
            if record.enrollment_date and record.enrollment_date > today_ist:
                raise ValidationError(
                    _("The enrollment date must be today or earlier.")
                )

    def action_mark_as_paid(self):
        self.ensure_one()

        if self.payment_state == 'paid':
            raise UserError(_("This enrollment is already marked as paid."))

        self.write({
            'payment_state': 'paid'
            # 'payment_date': fields.Date.today(),
        })

        self.message_post(
            body=_("Enrollment marked as paid by %s.") % self.env.user.name
        )

        return True

    def action_open_bill_popup(self):

        self.ensure_one()

        enrollment = self.sudo().search([
            ('id', '=', self.id)
        ], limit=1)

        if enrollment.payment_state == 'paid':
            raise ValidationError(
                _("This enrollment is already paid.")
            )


        return {
            'name': 'Create Bill Confirmation',
            'type': 'ir.actions.act_window',
            'res_model': 'enrollment.bill.popup',
            'view_mode': 'form',
            'target': 'new',
            'context': {
                'default_enrollment_id': self.id,
                'default_total_amount': self.total_amount,
                'default_total_sessions': self.total_sessions,
            }
        }

    @api.model
    def get_pending_enrollments(self, clinic_id):
        records = self.search([
            ('clinic_id', '=', clinic_id),
            ('payment_state', '=', 'bill_created'),
            ('active', '=', True),
        ], order="enrollment_date desc")
        today = date.today()
        result = []

        for rec in records:
            billing_lines = []

            for line in rec.line_ids:
                mrp = line._get_fixed_medicine_package_mrp()

                if mrp:
                    # Both the configured MRP and the amount entered on the
                    # enrollment line are GROSS values (GST included).
                    #
                    # If the product tax is configured as price-excluded, POS
                    # expects a tax-exclusive unit price.  Convert the inclusive
                    # MRP to the correct POS base before applying the discount.
                    # If the tax is already price-included, this helper simply
                    # returns the MRP unchanged.
                    discounted_amount = float(line.total_amount or 0.0)

                    # The invoice stores/display discount at normal percentage
                    # precision.  Calculate using that same percentage first, then
                    # adjust the pre-discount gross price so the final GST-inclusive
                    # amount still lands on exactly the Enrollment Total Amount.
                    discount_pct = 0.0
                    if mrp > 0 and discounted_amount < mrp:
                        discount_pct = round(
                            ((mrp - discounted_amount) / mrp) * 100.0,
                            2,
                        )

                    discount_factor = 1.0 - (discount_pct / 100.0)
                    gross_unit_price = discounted_amount
                    if discount_factor > 0:
                        gross_unit_price = discounted_amount / discount_factor

                    pos_unit_price = line._get_pos_unit_price_from_gross(
                        gross_unit_price
                    )

                    billing_lines.append({
                        "product_id": line.service_product_id.id,
                        "name": line.service_product_id.display_name,
                        "qty": 1,
                        "amount": discounted_amount,
                        "unit_price": pos_unit_price,
                        "gross_unit_price": gross_unit_price,
                        "discount": discount_pct,
                        "mrp": mrp,
                        "gross_target": discounted_amount,
                        "gst_rate": line.MEDICINE_GST_RATE,
                        "is_fixed_medicine_package": True,
                    })
                else:
                    billing_lines.append({
                        "product_id": line.service_product_id.id,
                        "name": line.service_product_id.display_name,
                        "qty": line.pos_qty,
                        "amount": line.total_amount,
                        "unit_price": line.therapy_amount,
                        "discount": 0.0,
                        "mrp": 0.0,
                        "is_fixed_medicine_package": False,
                    })

            result.append({
                "id": rec.id,
                "patient_id": rec.patient_id.partner_id.id if rec.patient_id.partner_id else False,
                "patient_name": rec.patient_id.name,
                "date": rec.enrollment_date.strftime('%d-%m-%Y') if rec.enrollment_date else "",
                "is_today": rec.enrollment_date == today,
                "bm_name": rec.doctor_id.name,
                "total_amount": rec.total_amount,
                "lines": billing_lines,
            })

        return result

    def copy(self, default=None):
        raise UserError(_("⚠️ Duplication of this record is not allowed."))

    @api.constrains('line_ids')
    def _check_empty_lines(self):
        for rec in self:
            if not rec.line_ids:
                raise ValidationError(_("You must add at least one enrollment service line before saving."))

    def _ist_date(self):

        utc = (datetime.now())
        td = timedelta(hours=5, minutes=30)
        ist_date = utc + td
        return ist_date.date()

    def unlink(self):
        for record in self:
            if record.payment_state == 'paid':
                raise UserError(_("You cannot delete an enrollment that has already been paid."))
            record.active = False
        # Do not call super() → prevents actual deletion
        return True

    def action_archive(self):
        # 1. Check if the action was triggered from our locked-down dashboard
        if self.env.context.get('block_archive'):
            raise UserError("You cannot archive records directly from the Dashboard view.")

        # 2. Otherwise, allow normal archiving behavior
        return super().action_archive()

class EnrollmentLine(models.Model):
    _name = 'patient.enrollment.line'
    _description = 'Patient Enrollment Line'

    # Medicine-package business rule used across all companies.
    # Product Sales Price is maintained EXCLUDING GST in Odoo; the customer-facing
    # package MRP is always treated as 5% GST-inclusive.  The POS line itself gets
    # the active POS company's existing 5% GST Sales tax from JavaScript, so the
    # product does not need a separate manual tax assignment in every company.
    MEDICINE_GST_RATE = 5.0
    MEDICINE_PACKAGE_PRODUCT_NAMES = {
        '90 Days Oral Medicine Package',
        '180 Days Oral Medicine Package',
        '270 Days Oral Medicine Package',
        '365 Days Oral Medicine Package',
    }

    def _is_fixed_medicine_package(self):
        self.ensure_one()
        return bool(
            self.service_product_id
            and self.service_product_id.name in self.MEDICINE_PACKAGE_PRODUCT_NAMES
        )

    def _get_fixed_medicine_package_mrp(self):
        """Return the medicine package MRP including the fixed 5% GST.

        We deliberately do not read ``product.taxes_id`` here.  In this database
        the same medicine-package rule is used Pan India across multiple companies.
        ``list_price`` stays the tax-exclusive product Sales Price and the customer
        MRP is always Sales Price + 5% GST.

        Example: 4,760.95 Sales Price -> about 4,999.00 customer MRP.
        """
        self.ensure_one()
        if not self._is_fixed_medicine_package():
            return 0.0

        base_price = float(self.service_product_id.list_price or 0.0)
        if base_price <= 0:
            raise ValidationError(_(
                'Please configure a Sales Price greater than 0 for %s before using it in enrollment.'
            ) % self.service_product_id.display_name)

        gross_mrp = base_price * (1.0 + self.MEDICINE_GST_RATE / 100.0)
        return round(gross_mrp, 2)

    def _get_pos_unit_price_from_gross(self, gross_amount):
        """Fallback tax-exclusive POS price for the fixed 5% medicine GST rule.

        The POS JavaScript will use the actual current-company 5% GST tax and will
        choose gross or tax-exclusive price according to that tax's ``price_include``
        setting.  This method remains as the tax-exclusive fallback returned in the
        billing payload.
        """
        self.ensure_one()
        gross_amount = float(gross_amount or 0.0)
        if gross_amount <= 0:
            return gross_amount
        return gross_amount / (1.0 + self.MEDICINE_GST_RATE / 100.0)

    enrollment_id = fields.Many2one(
        'patient.enrollment',
        string="Enrollment",
        required=True,
        ondelete='cascade'
    )

    service_product_id = fields.Many2one(
        'product.product',
        string="Service",
        domain="[('detailed_type','=','service'), ('available_in_pos', '=', True)]",
        required=True,
        index=True,
    )

    service_config_id = fields.Many2one(
        'patient.enrollment.service.config',
        string='Service Configuration',
        compute='_compute_service_config_id',
        store=True,
        readonly=True,
        index=True,
    )

    service_category = fields.Selection(
        related='service_config_id.service_category',
        readonly=True,
    )
    quantity_mode = fields.Selection(
        related='service_config_id.quantity_mode',
        readonly=True,
    )
    show_total_amount = fields.Boolean(
        related='service_config_id.show_total_amount',
        readonly=True,
    )
    show_unit_amount = fields.Boolean(
        related='service_config_id.show_unit_amount',
        readonly=True,
    )
    require_positive_quantity = fields.Boolean(
        related='service_config_id.require_positive_quantity',
        readonly=True,
    )

    total_amount = fields.Integer(
        string="Total Amount",
        tracking=True
    )

    total_sessions = fields.Integer(
        string="Sessions",
        compute="_compute_total_sessions",
        store=True,
        tracking=True
    )

    used_sessions = fields.Integer(
        string="Used Sessions",
        tracking=True
    )

    therapy_amount = fields.Float(
        string="Per Session Amount",
        compute="_compute_therapy_amount",
        store=True
    )

    pos_qty = fields.Integer(
        string="Days",
        tracking=True
    )

    @api.depends('service_product_id')
    def _compute_service_config_id(self):
        products = self.mapped('service_product_id')
        configs = self.env['patient.enrollment.service.config'].with_context(
            active_test=False
        ).search([
            ('product_id', 'in', products.ids)
        ]) if products else self.env['patient.enrollment.service.config']

        config_by_product = {config.product_id.id: config for config in configs}
        for rec in self:
            rec.service_config_id = config_by_product.get(rec.service_product_id.id)

    @api.onchange('service_product_id')
    def _onchange_service_product_id(self):
        self.total_amount = 0
        self.pos_qty = 0
        self.used_sessions = 0
        self.therapy_amount = 0

        if not self.service_product_id:
            self.service_config_id = False
            return

        config = self.env['patient.enrollment.service.config'].get_config_for_product(
            self.service_product_id
        )
        self.service_config_id = config

        if not config or not config.active:
            return {
                'warning': {
                    'title': _('Service Not Configured'),
                    'message': _(
                        'This service has no active Enrollment Service Configuration. '
                        'Please configure it before using it in an enrollment.'
                    ),
                }
            }

        self.pos_qty = config.default_quantity

        # Fixed medicine packages always start at the GST-INCLUSIVE MRP.
        # Do not depend on product.taxes_id or company tax configuration here.
        # The frontend Sales Price is treated as GST-exclusive and 5% GST is
        # added by this business rule.
        if self._is_fixed_medicine_package():
            base_price = float(self.service_product_id.list_price or 0.0)
            if base_price <= 0:
                raise ValidationError(_(
                    'Please configure a Sales Price greater than 0 for %s before using it in enrollment.'
                ) % self.service_product_id.display_name)

            medicine_mrp = round(
                base_price * (1.0 + self.MEDICINE_GST_RATE / 100.0),
                2,
            )

            self.pos_qty = 1
            # total_amount is an Integer field, so round to the nearest rupee.
            # Example: 5714.29 + 5%% GST = 6000.0045 -> 6000.
            self.total_amount = int(round(medicine_mrp))
            return

    @api.depends('total_amount', 'pos_qty')
    def _compute_therapy_amount(self):
        for rec in self:
            if rec.pos_qty > 0:
                rec.therapy_amount = rec.total_amount / rec.pos_qty
            else:
                rec.therapy_amount = 0

    @api.depends(
        'service_product_id',
        'service_config_id',
        'pos_qty'
    )
    def _compute_total_sessions(self):
        for rec in self:
            if rec.service_config_id and rec.service_config_id.counts_as_sessions:
                rec.total_sessions = rec.pos_qty
            else:
                rec.total_sessions = 0

    @api.constrains('service_product_id')
    def _check_service_configuration(self):
        Config = self.env['patient.enrollment.service.config']
        for rec in self:
            if not rec.service_product_id:
                continue

            config = Config.get_config_for_product(rec.service_product_id)
            if not config or not config.active:
                raise ValidationError(_(
                    'Service "%s" is not configured for enrollment. '
                    'Please create/activate its Enrollment Service Configuration first.'
                ) % rec.service_product_id.display_name)

    @api.constrains('pos_qty', 'service_product_id', 'service_config_id')
    def _check_treatment_qty(self):
        for rec in self:
            if (
                rec.service_product_id
                and rec.service_config_id
                and rec.service_config_id.require_positive_quantity
                and rec.pos_qty <= 0
            ):
                raise ValidationError(
                    _("The quantity (Days) for %s must be greater than 0.")
                    % rec.service_product_id.display_name
                )

    @api.constrains('service_product_id', 'pos_qty', 'total_amount')
    def _check_fixed_medicine_package(self):
        for rec in self:
            mrp = rec._get_fixed_medicine_package_mrp()
            if not mrp:
                continue

            if rec.pos_qty != 1:
                raise ValidationError(_(
                    '%s must always have quantity 1.'
                ) % rec.service_product_id.display_name)

            if rec.total_amount <= 0:
                raise ValidationError(_(
                    'The discounted amount for %s must be greater than 0.'
                ) % rec.service_product_id.display_name)

            if rec.total_amount > mrp:
                raise ValidationError(_(
                    '%s has a maximum MRP of Rs. %s. You may discount it, '
                    'but the amount cannot be higher than MRP.'
                ) % (rec.service_product_id.display_name, int(mrp)))

    # @api.constrains('therapy_amount')
    # def _check_therapy_amount_decimals(self):
    #     for rec in self:
    #         if rec.therapy_amount and not rec.therapy_amount.is_integer():
    #             raise ValidationError(
    #                 _(
    #                     "The Per Session Amount must be a whole number. "
    #                     "Decimal values like %s are not allowed."
    #                 ) % rec.therapy_amount
    #             )


class ProductProduct(models.Model):
    _inherit = 'product.product'

    @api.depends('name')
    @api.depends_context('show_custom_regeneration_name')
    def _compute_display_name(self):
        super()._compute_display_name()

        if not self.env.context.get('show_custom_regeneration_name'):
            return

        configs = self.env['patient.enrollment.service.config'].with_context(
            active_test=False
        ).search([
            ('product_id', 'in', self.ids),
            ('display_name_override', '!=', False),
        ])
        override_by_product = {
            config.product_id.id: config.display_name_override
            for config in configs
            if config.display_name_override
        }

        for product in self:
            override = override_by_product.get(product.id)
            if override:
                product.display_name = override

