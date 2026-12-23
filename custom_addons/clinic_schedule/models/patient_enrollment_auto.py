from odoo import models, fields, api, _
from datetime import datetime, timedelta, time
import pytz
import logging

_logger = logging.getLogger(__name__)

WEEKDAY_FIELD_MAP = {
    0: 'day_mon',
    1: 'day_tue',
    2: 'day_wed',
    3: 'day_thu',
    4: 'day_fri',
    5: 'day_sat',
    6: 'day_sun',
}


class ClinicScheduleAppointmentAuto(models.Model):
    _inherit = 'clinic.schedule.appointment'

    is_auto_slotted = fields.Boolean(
        string='Auto-Slotted from Enrollment',
        default=False,
        copy=False,
        index=True,
    )
    is_manual_override = fields.Boolean(
        string='Manually Adjusted',
        default=False,
        copy=False,
        index=True,
    )


class ClinicTherapistBaseReturn(models.Model):
    _inherit = 'clinic.therapist'

    @api.onchange('base_branch_id')
    def _onchange_base_branch_sync_allowed(self):
        for rec in self:
            if rec.base_branch_id and rec.base_branch_id.id not in rec.allowed_branch_ids.ids:
                rec.allowed_branch_ids = [(4, rec.base_branch_id.id)]

    def _ensure_base_branch_in_allowed(self):
        if self.env.context.get('skip_base_branch_sync'):
            return
        for rec in self:
            if (
                rec.base_branch_id
                and not rec.is_floater_request
                and (rec.vendor_id or '').upper() != 'SELF'
                and rec.base_branch_id.id not in rec.allowed_branch_ids.ids
            ):
                rec.with_context(skip_base_branch_sync=True).sudo().write({
                    'allowed_branch_ids': [(4, rec.base_branch_id.id)]
                })

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._ensure_base_branch_in_allowed()
        return records

    def write(self, vals):
        res = super().write(vals)
        if 'base_branch_id' in vals or 'allowed_branch_ids' in vals:
            self._ensure_base_branch_in_allowed()
        return res

    @api.model
    def _cron_return_therapists_to_base_branch(self):
        """Returns therapists to base_branch_id on the next day unless they have therapies booked elsewhere."""
        local_tz = pytz.timezone('Asia/Kolkata')
        today = datetime.now(local_tz).date()
        start_today_utc = local_tz.localize(datetime.combine(today, time.min)).astimezone(pytz.utc).replace(tzinfo=None)

        Appointment = self.env['clinic.schedule.appointment'].sudo()
        therapists = self.sudo().search([
            ('active', '=', True),
            ('is_buffer', '=', False),
            ('is_floater_request', '=', False),
            ('base_branch_id', '!=', False),
        ])

        returned = 0
        for t in therapists:
            base_id = t.base_branch_id.id
            if set(t.allowed_branch_ids.ids) == {base_id}:
                continue

            # Never alter a therapist who already has active sessions at another branch from today onward
            other_branch_apps = Appointment.search_count([
                ('therapist_id', '=', t.id),
                ('clinic_id', '!=', base_id),
                ('start_datetime', '>=', start_today_utc),
                ('attendance_state', 'in', ['scheduled', 'in_progress']),
            ])
            if other_branch_apps:
                continue

            t.write({'allowed_branch_ids': [(6, 0, [base_id])]})
            returned += 1

        _logger.info("Base Branch Auto-Return (%s): Restored %s therapist(s) to their base clinic.", today, returned)
        return True


class ClinicPatientSticky(models.Model):
    _inherit = 'clinic.patient'

    @api.depends(
        'enrollment_ids.state',
        'enrollment_ids.active',
        'enrollment_ids.payment_state',
        'enrollment_ids.total_sessions',
        'enrollment_ids.used_sessions',
    )
    def _compute_active_enrollment_id(self):
        Enrollment = self.env['patient.enrollment'].sudo().with_context(active_test=False)
        for patient in self:
            paid_active = Enrollment.search([
                ('patient_id', '=', patient.id),
                ('active', '=', True),
                ('state', '=', 'active'),
                ('payment_state', '=', 'paid'),
            ], order='enrollment_date asc, id asc')
            with_therapies = paid_active.filtered(
                lambda e: ((e.total_sessions or 0) - (e.used_sessions or 0)) > 0
            )
            therapist_assisted = with_therapies.filtered(
                lambda e: e.enrollment_type in ('clinic', 'home')
            )
            chosen = therapist_assisted[:1] or with_therapies[:1] or paid_active[:1]
            patient.active_enrollment_id = chosen if chosen else False

    sticky_therapist_id = fields.Many2one(
        'clinic.therapist',
        string='Preferred Sticky Therapist',
        compute='_compute_sticky_therapist',
        store=True,
    )
    sticky_therapist_rating = fields.Float(
        string='Therapist Stickiness Rating (1-5)',
        compute='_compute_sticky_therapist',
        store=True,
        digits=(2, 1),
    )

    def _compute_patient_sticky_scores(self, patient):
        """Option A: credits actual treating therapist in patient.session and penalizes mismatched scheduled therapists."""
        Session = self.env['patient.session'].sudo()
        Appointment = self.env['clinic.schedule.appointment'].sudo()

        raw_sessions = Session.search([
            ('patient_id', '=', patient.id),
            ('active', '=', True),
            ('therapist_id', '!=', False),
            ('session_type', '!=', 'self'),
        ], order='session_date asc, id asc')

        local_tz = pytz.timezone('Asia/Kolkata')
        completed_apps = Appointment.search([
            ('patient_id', '=', patient.id),
            ('slot_type', '=', 'patient'),
            ('attendance_state', '=', 'completed'),
        ])
        completed_pairs = set()
        for app in completed_apps:
            if not app.start_datetime:
                continue
            app_date = pytz.utc.localize(app.start_datetime).astimezone(local_tz).date()
            tid = app.actual_therapist_id.id or app.therapist_id.id
            if tid:
                completed_pairs.add((app_date, tid))

        sessions = raw_sessions.filtered(
            lambda s: s.session_date and (s.session_date, s.therapist_id.id) in completed_pairs
        )

        if not sessions:
            return {}, 0, 0

        total = len(sessions)
        scores = {}
        switches = 0
        prev_t_id = None

        for idx, s in enumerate(sessions):
            t_id = s.therapist_id.id
            recency_weight = 1.0 + (idx / max(total, 1)) * 0.5
            scores[t_id] = scores.get(t_id, 0.0) + recency_weight
            if prev_t_id and prev_t_id != t_id:
                switches += 1
            prev_t_id = t_id

        # Penalize therapists who were scheduled on the board but skipped (therapist mismatch)
        mismatches = Appointment.search([
            ('patient_id', '=', patient.id),
            ('slot_type', '=', 'patient'),
            ('is_therapist_mismatch', '=', True),
            ('therapist_id', '!=', False),
        ])
        for m in mismatches:
            scheduled_tid = m.therapist_id.id
            if scheduled_tid in scores:
                scores[scheduled_tid] = max(0.1, scores[scheduled_tid] - 0.75)

        return scores, total, switches

    @api.depends('session_ids.therapist_id', 'session_ids.active')
    def _compute_sticky_therapist(self):
        Session = self.env['patient.session'].sudo()
        for patient in self:
            if not patient.id:
                patient.sticky_therapist_id = False
                patient.sticky_therapist_rating = 0.0
                continue

            scores, total, switches = self._compute_patient_sticky_scores(patient)
            if not scores:
                patient.sticky_therapist_id = False
                patient.sticky_therapist_rating = 0.0
                continue

            best_t_id = max(scores, key=scores.get)
            actual_sessions_with_best = Session.search_count([
                ('patient_id', '=', patient.id),
                ('active', '=', True),
                ('therapist_id', '=', best_t_id),
            ])

            share_ratio = actual_sessions_with_best / max(total, 1)
            switch_ratio = switches / max(total - 1, 1) if total > 1 else 0.0
            score = 1.0 + (4.0 * share_ratio * (1.0 - 0.35 * switch_ratio))
            score = round(min(5.0, max(1.0, score)), 1)

            patient.sticky_therapist_id = best_t_id
            patient.sticky_therapist_rating = score

        self._upgrade_unassigned_upcoming_slots()

    def _upgrade_unassigned_upcoming_slots(self):
        """Upgrades untouched UNASSIGNED auto-slots for today/tomorrow once a sticky therapist is learned."""
        Appointment = self.env['clinic.schedule.appointment'].sudo().with_context(bypass_matrix_lock=True)
        local_tz = pytz.timezone('Asia/Kolkata')
        today = datetime.now(local_tz).date()
        tomorrow = today + timedelta(days=1)

        for target_day in (today, tomorrow):
            start_utc = local_tz.localize(datetime.combine(target_day, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
            end_utc = local_tz.localize(datetime.combine(target_day, time.max)).astimezone(pytz.utc).replace(tzinfo=None)

            for patient in self:
                if not patient.sticky_therapist_id:
                    continue
                unassigned_apps = Appointment.search([
                    ('patient_id', '=', patient.id),
                    ('slot_type', '=', 'patient'),
                    ('therapist_id', '=', False),
                    ('is_manual_override', '=', False),
                    ('attendance_state', '=', 'scheduled'),
                    ('start_datetime', '>=', start_utc),
                    ('start_datetime', '<=', end_utc),
                ])
                patient.sudo()._compute_active_enrollment_id()
                for app in unassigned_apps:
                    enr = patient.active_enrollment_id
                    if (
                        not enr
                        or not enr.active
                        or enr.payment_state != 'paid'
                        or enr.state != 'active'
                or enr.enrollment_type == 'self'
                        or enr.clinic_id.id != app.clinic_id.id
                        or enr.enrollment_type == 'self'
                        or ((enr.total_sessions or 0) - (enr.used_sessions or 0)) <= 0
                    ):
                        continue
                    t_id, s_utc, e_utc = enr._find_best_slot_for_date(target_day)
                    if t_id:
                        app.write({
                            'therapist_id': t_id,
                            'start_datetime': s_utc,
                            'end_datetime': e_utc,
                        })
                        app._ensure_therapist_lunch_break(t_id, app.clinic_id.id, target_day)
                        app.message_post(body=_(
                            "<b>Auto-Assigned Sticky Therapist:</b> Upgraded from Unassigned to <b>%s</b> (Rating: %.1f / 5.0)."
                        ) % (app.therapist_id.name, patient.sticky_therapist_rating))


class ClinicScheduleAppointmentSmartOps(models.Model):
    _inherit = 'clinic.schedule.appointment'

    def _is_therapist_eligible_for_clinic_day(self, therapist, clinic_id, target_date, start_day_utc, end_day_utc):
        """Checks base/allowed branch and ensures therapist is not working at another clinic that day."""
        if not therapist or not therapist.exists() or not therapist.active or therapist.state != 'active':
            return False
        if therapist.is_buffer or therapist.is_floater_request:
            return False

        in_clinic = (
            (therapist.base_branch_id and therapist.base_branch_id.id == clinic_id)
            or (clinic_id in therapist.allowed_branch_ids.ids)
        )
        if not in_clinic:
            return False

        deployed_elsewhere = self.sudo().search_count([
            ('therapist_id', '=', therapist.id),
            ('clinic_id', '!=', clinic_id),
            ('start_datetime', '>=', start_day_utc),
            ('start_datetime', '<=', end_day_utc),
            ('attendance_state', '!=', 'no_show'),
        ])
        return deployed_elsewhere == 0

    def _ensure_therapist_lunch_break(self, therapist_id, clinic_id, target_date):
        """Auto-inserts a 1-hour lunch slot between 1 PM and 3 PM IST once a therapist has >= 4 sessions."""
        if not therapist_id or not clinic_id or not target_date:
            return False

        therapist = self.env['clinic.therapist'].sudo().browse(int(therapist_id))
        if not therapist.exists() or therapist.is_buffer or therapist.is_floater_request:
            return False

        local_tz = pytz.timezone('Asia/Kolkata')
        start_day_utc = local_tz.localize(datetime.combine(target_date, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end_day_utc = local_tz.localize(datetime.combine(target_date, time.max)).astimezone(pytz.utc).replace(tzinfo=None)

        day_apps = self.sudo().search([
            ('therapist_id', '=', therapist.id),
            ('start_datetime', '>=', start_day_utc),
            ('start_datetime', '<=', end_day_utc),
            ('attendance_state', '!=', 'no_show'),
        ])

        if any(a.slot_type == 'lunch' for a in day_apps):
            return False
        if sum(1 for a in day_apps if a.slot_type == 'patient') < 4:
            return False

        for hr in (13, 14):
            lunch_start_local = local_tz.localize(datetime.combine(target_date, time(hr, 0)))
            lunch_end_local = lunch_start_local + timedelta(hours=1)
            l_start_utc = lunch_start_local.astimezone(pytz.utc).replace(tzinfo=None)
            l_end_utc = lunch_end_local.astimezone(pytz.utc).replace(tzinfo=None)

            if not any(a.start_datetime < l_end_utc and a.end_datetime > l_start_utc for a in day_apps):
                lunch_app = self.sudo().with_context(bypass_matrix_lock=True).create({
                    'clinic_id': int(clinic_id),
                    'therapist_id': therapist.id,
                    'slot_type': 'lunch',
                    'attendance_state': 'scheduled',
                    'start_datetime': l_start_utc,
                    'end_datetime': l_end_utc,
                })
                lunch_app.message_post(body=_("<b>Auto-Scheduled Lunch Break:</b> Protected 1-hour break after 4+ sessions."))
                return lunch_app
        return False

    def _find_replacement_therapist_for_slot(self):
        """Finds the best available same-gender therapist at this clinic for this appointment's exact window."""
        self.ensure_one()
        if self.slot_type != 'patient' or not self.clinic_id or not self.start_datetime or not self.end_datetime:
            return False

        local_tz = pytz.timezone('Asia/Kolkata')
        target_date = pytz.utc.localize(self.start_datetime).astimezone(local_tz).date()
        start_day_utc = local_tz.localize(datetime.combine(target_date, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end_day_utc = local_tz.localize(datetime.combine(target_date, time.max)).astimezone(pytz.utc).replace(tzinfo=None)

        daily_states = self.env['clinic.therapist.daily.state'].sudo().search([('target_date', '=', target_date)])
        absent_map = {s.therapist_id.id: s for s in daily_states}

        p_gen = (getattr(self.patient_id, 'gender', '') or '').lower()
        target_gen = 'm' if p_gen in ['m', 'male'] else ('f' if p_gen in ['f', 'female'] else False)

        candidate_list = []
        if self.patient_id and self.patient_id.sticky_therapist_id:
            candidate_list.append(self.patient_id.sticky_therapist_id)

        branch_staff = self.env['clinic.therapist'].sudo().search([
            ('active', '=', True),
            ('state', '=', 'active'),
            ('is_buffer', '=', False),
            ('is_floater_request', '=', False),
            ('vendor_id', '!=', 'SELF'),
            '|', ('base_branch_id', '=', self.clinic_id.id), ('allowed_branch_ids', 'in', self.clinic_id.id),
        ])
        for t in branch_staff:
            if t not in candidate_list:
                candidate_list.append(t)

        local_start_hr = pytz.utc.localize(self.start_datetime).astimezone(local_tz).hour
        valid_options = []

        for t in candidate_list:
            if self.therapist_id and t.id == self.therapist_id.id:
                continue
            if not self._is_therapist_eligible_for_clinic_day(t, self.clinic_id.id, target_date, start_day_utc, end_day_utc):
                continue
            if target_gen and t.gender and t.gender.lower() != target_gen:
                continue

            st = absent_map.get(t.id)
            if st:
                if st.action_type in ['no_show', 'wo', 'leave']:
                    continue
                if st.action_type == 'late' and local_start_hr < st.expected_hour:
                    continue

            t_day_apps = self.sudo().search([
                ('therapist_id', '=', t.id),
                ('start_datetime', '>=', start_day_utc),
                ('start_datetime', '<=', end_day_utc),
                ('attendance_state', '!=', 'no_show'),
            ])
            if not any(a.start_datetime < self.end_datetime and a.end_datetime > self.start_datetime for a in t_day_apps):
                is_sticky = bool(self.patient_id and self.patient_id.sticky_therapist_id.id == t.id)
                load = sum(1 for a in t_day_apps if a.slot_type == 'patient')
                valid_options.append((0 if is_sticky else 1, load, t))

        if not valid_options:
            return False

        valid_options.sort(key=lambda item: (item[0], item[1]))
        return valid_options[0][2]

    @api.model
    def _cron_reconcile_eod_slots(self):
        """Runs nightly at 10:30 PM IST: marks uncompleted patient slots from today as no_show."""
        local_tz = pytz.timezone('Asia/Kolkata')
        today = datetime.now(local_tz).date()
        start_utc = local_tz.localize(datetime.combine(today, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end_utc = local_tz.localize(datetime.combine(today, time.max)).astimezone(pytz.utc).replace(tzinfo=None)

        stale_apps = self.sudo().with_context(bypass_matrix_lock=True).search([
            ('slot_type', '=', 'patient'),
            ('attendance_state', 'in', ['scheduled', 'in_progress']),
            ('start_datetime', '<=', end_utc),
        ])
        if stale_apps:
            stale_apps.write({'attendance_state': 'no_show'})
            for app in stale_apps:
                app.message_post(body=_("<b>System EOD Reconciliation:</b> Session was not completed by end of day and was auto-marked No-Show."))
        _logger.info("EOD Slot Reconciliation (%s): Marked %s uncompleted slots as No-Show.", today, len(stale_apps))
        self.env['patient.enrollment'].sudo()._cron_generate_next_day_slots()
        return True

    @api.model
    def get_clinic_open_slots_for_patient(self, patient_id, clinic_id, target_date):
        """Returns available 1-hour start hours (IST) within the clinic's operating hours for gender-matched staff."""
        patient = self.env['clinic.patient'].sudo().browse(int(patient_id))
        clinic = self.env['clinic.clinic'].sudo().browse(int(clinic_id))
        if not patient.exists() or not clinic.exists():
            return []
        has_assisted = self.env['patient.enrollment'].sudo().search_count([
            ('patient_id', '=', patient.id),
            ('clinic_id', '=', clinic.id),
            ('active', '=', True),
            ('payment_state', '=', 'paid'),
            ('state', '=', 'active'),
            ('enrollment_type', 'in', ['clinic', 'home']),
            ('total_sessions', '>', 0),
        ])
        if not has_assisted:
            return []

        local_tz = pytz.timezone('Asia/Kolkata')
        start_day_utc = local_tz.localize(datetime.combine(target_date, time.min)).astimezone(pytz.utc).replace(
            tzinfo=None)
        end_day_utc = local_tz.localize(datetime.combine(target_date, time.max)).astimezone(pytz.utc).replace(
            tzinfo=None)

        open_hr = int(clinic.operating_start_hour or 10)
        close_hr = int(clinic.operating_end_hour or 20)
        p_gen = (getattr(patient, 'gender', '') or '').lower()

        daily_states = self.env['clinic.therapist.daily.state'].sudo().search([('target_date', '=', target_date)])
        absent_ids = {s.therapist_id.id for s in daily_states if s.action_type in ['no_show', 'wo', 'leave']}

        staff = self.env['clinic.therapist'].sudo().search([
            ('active', '=', True),
            ('state', '=', 'active'),
            ('is_buffer', '=', False),
            ('is_floater_request', '=', False),
            '|', ('base_branch_id', '=', clinic.id), ('allowed_branch_ids', 'in', clinic.id),
        ])

        eligible_staff = self.env['clinic.therapist']
        for t in staff:
            if t.id in absent_ids:
                continue
            if not self._is_therapist_eligible_for_clinic_day(t, clinic.id, target_date, start_day_utc, end_day_utc):
                continue
            t_gen = (t.gender or '').lower()
            if p_gen and t_gen and (
                    (p_gen in ['m', 'male'] and t_gen in ['f', 'female']) or
                    (p_gen in ['f', 'female'] and t_gen in ['m', 'male'])
            ):
                continue
            eligible_staff |= t

        if not eligible_staff:
            return []

        busy_apps = self.sudo().search([
            ('therapist_id', 'in', eligible_staff.ids),
            ('start_datetime', '>=', start_day_utc),
            ('start_datetime', '<=', end_day_utc),
            ('attendance_state', '!=', 'no_show'),
        ])

        available_hours = []
        for hr in range(open_hr, close_hr):  # Last 1-hr slot starts at close_hr - 1
            s_utc = local_tz.localize(datetime.combine(target_date, time(hr, 0))).astimezone(pytz.utc).replace(
                tzinfo=None)
            e_utc = s_utc + timedelta(hours=1)
            # At least one eligible therapist is free during [s_utc, e_utc]
            has_free_therapist = any(
                not any(a.therapist_id.id == t.id and a.start_datetime < e_utc and a.end_datetime > s_utc for a in
                        busy_apps)
                for t in eligible_staff
            )
            if has_free_therapist:
                available_hours.append(hr)
        return available_hours

    @api.model
    def _cron_notify_unslotted_patients_self_book(self):
        """Sends WhatsApp slot options to active paid patients with remaining sessions not yet in tomorrow's slotter."""
        local_tz = pytz.timezone('Asia/Kolkata')
        tomorrow = datetime.now(local_tz).date() + timedelta(days=1)
        start_utc = local_tz.localize(datetime.combine(tomorrow, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end_utc = local_tz.localize(datetime.combine(tomorrow, time.max)).astimezone(pytz.utc).replace(tzinfo=None)

        already_slotted_pids = set(self.sudo().search([
            ('slot_type', '=', 'patient'),
            ('start_datetime', '>=', start_utc),
            ('start_datetime', '<=', end_utc),
            ('attendance_state', '!=', 'no_show'),
        ]).mapped('patient_id').ids)

        active_patients = self.env['clinic.patient'].sudo().search([
            ('patient_status', '=', 'active'),
            ('active_enrollment_id', '!=', False),
        ])

        notified_pids = set()
        for p in active_patients:
            if p.id in already_slotted_pids or p.id in notified_pids:
                continue
            enr = p.active_enrollment_id
            if (
                not enr
                or not enr.active
                or enr.payment_state != 'paid'
                or enr.state != 'active'
                or ((enr.total_sessions or 0) - (enr.used_sessions or 0)) <= 0
                or not enr._is_date_matching_slotting_days(tomorrow)
            ):
                continue

            open_hrs = self.get_clinic_open_slots_for_patient(p.id, enr.clinic_id.id, tomorrow)
            if not open_hrs:
                continue

            slot_labels = [
                f"{(h % 12 or 12)}:00 {'AM' if h < 12 else 'PM'}"
                for h in open_hrs[:3]  # Meta Quick-Reply supports up to 3 buttons
            ]
            # Queue via clinic_whatsapp interactive template / queue
            self.env['whatsapp.message.queue'].sudo().create({
                'patient_id': p.id,
                'clinic_id': enr.clinic_id.id,
                'phone': getattr(p, 'phone', False) or getattr(p, 'mobile', False),
                'template_code': 'self_book_open_slots',
                'payload_json': str({
                    'patient_id': p.id,
                    'clinic_id': enr.clinic_id.id,
                    'target_date': str(tomorrow),
                    'open_hours': open_hrs[:3],
                    'slot_labels': slot_labels,
                }),
            })
            notified_pids.add(p.id)
        return True

    @api.model
    def action_patient_self_book_slot(self, patient_id, clinic_id, target_date_str, chosen_hour):
        """Books the patient's chosen slot directly into the matrix with concurrency lock."""
        local_tz = pytz.timezone('Asia/Kolkata')
        target_date = fields.Date.from_string(target_date_str)
        hr = int(chosen_hour)

        # Lock clinic row to prevent race-condition double booking when two patients tap simultaneously
        self.env.cr.execute("SELECT id FROM clinic_clinic WHERE id = %s FOR UPDATE", [int(clinic_id)])

        open_hrs = self.get_clinic_open_slots_for_patient(patient_id, clinic_id, target_date)
        if hr not in open_hrs:
            return {'status': 'full',
                    'message': _('Sorry, that slot was just taken. Please pick another available time.')}

        s_utc = local_tz.localize(datetime.combine(target_date, time(hr, 0))).astimezone(pytz.utc).replace(tzinfo=None)
        e_utc = s_utc + timedelta(hours=1)

        # Pick sticky therapist first if free at hr, else lowest-load eligible therapist
        enr = self.env['patient.enrollment'].sudo().search([
            ('patient_id', '=', int(patient_id)),
            ('clinic_id', '=', int(clinic_id)),
            ('payment_state', '=', 'paid'),
            ('active', '=', True),
            ('state', '=', 'active'),
        ], limit=1)
        preferred_tid = enr.patient_id.sticky_therapist_id.id if enr else False

        start_day_utc = local_tz.localize(datetime.combine(target_date, time.min)).astimezone(pytz.utc).replace(
            tzinfo=None)
        end_day_utc = local_tz.localize(datetime.combine(target_date, time.max)).astimezone(pytz.utc).replace(
            tzinfo=None)
        p_gen = (getattr(self.env['clinic.patient'].sudo().browse(int(patient_id)), 'gender', '') or '').lower()

        chosen_tid = False
        for t in self.env['clinic.therapist'].sudo().search([
            ('active', '=', True), ('state', '=', 'active'),
            ('is_buffer', '=', False), ('is_floater_request', '=', False),
            ('vendor_id', '!=', 'SELF'),
            '|', ('base_branch_id', '=', int(clinic_id)), ('allowed_branch_ids', 'in', int(clinic_id)),
        ]):
            if not self._is_therapist_eligible_for_clinic_day(t, int(clinic_id), target_date, start_day_utc,
                                                              end_day_utc):
                continue
            t_gen = (t.gender or '').lower()
            if p_gen and t_gen and ((p_gen in ['m', 'male'] and t_gen in ['f', 'female']) or (
                    p_gen in ['f', 'female'] and t_gen in ['m', 'male'])):
                continue
            conflict = self.sudo().search_count([
                ('therapist_id', '=', t.id),
                ('start_datetime', '<', e_utc),
                ('end_datetime', '>', s_utc),
                ('attendance_state', '!=', 'no_show'),
            ])
            if not conflict:
                chosen_tid = t.id
                if t.id == preferred_tid:
                    break

        app = self.sudo().with_context(bypass_matrix_lock=True).create({
            'clinic_id': int(clinic_id),
            'therapist_id': chosen_tid,
            'patient_id': int(patient_id),
            'slot_type': 'patient',
            'visit_type': 'clinic',
            'attendance_state': 'scheduled',
            'start_datetime': s_utc,
            'end_datetime': e_utc,
            'is_auto_slotted': True,
        })
        if chosen_tid:
            app._ensure_therapist_lunch_break(chosen_tid, int(clinic_id), target_date)
        app.message_post(body=_(
            "<b>Patient Self-Booked via WhatsApp:</b> Confirmed %s slot.") % f"{hr % 12 or 12}:00 {'AM' if hr < 12 else 'PM'}")
        return {'status': 'booked', 'appointment_id': app.id}


class PatientEnrollmentAutoSlot(models.Model):
    _inherit = 'patient.enrollment'

    remaining_sessions = fields.Integer(
        string='Remaining Sessions',
        compute='_compute_remaining_sessions_cs',
    )

    @api.depends('total_sessions', 'used_sessions')
    def _compute_remaining_sessions_cs(self):
        for rec in self:
            new_remaining = (rec.total_sessions or 0) - (rec.used_sessions or 0)
            rec.remaining_sessions = new_remaining
            status_needs_update = False
            if new_remaining <= 0 and rec.state != 'completed':
                rec.state = 'completed'
                status_needs_update = True
            elif new_remaining > 0 and rec.state != 'active':
                rec.state = 'active'
                status_needs_update = True
            if status_needs_update and rec.id:
                rec._update_patient_status()

    @api.depends('total_sessions', 'used_sessions')
    def _compute_remaining_sessions(self):
        for rec in self:
            rec.remaining_sessions = (rec.total_sessions or 0) - (rec.used_sessions or 0)

    def _is_date_matching_slotting_days(self, target_date):
        self.ensure_one()
        if self.day_everyday:
            return True
        field_name = WEEKDAY_FIELD_MAP.get(target_date.weekday())
        return bool(field_name and getattr(self, field_name, False))

    def _get_sticky_therapist_candidates(self, target_date, start_day_utc, end_day_utc):
        """Returns active, gender-compliant, base/allowed-branch therapists ranked by sticky score."""
        self.ensure_one()
        patient = self.patient_id
        clinic = self.clinic_id
        if not patient or not clinic:
            return self.env['clinic.therapist']

        scores, _, _ = self.env['clinic.patient'].sudo()._compute_patient_sticky_scores(patient)
        if not scores:
            return self.env['clinic.therapist']

        ranked_ids = sorted(scores.keys(), key=lambda tid: scores[tid], reverse=True)

        daily_states = self.env['clinic.therapist.daily.state'].sudo().search([
            ('target_date', '=', target_date)
        ])
        absent_ids = {
            st.therapist_id.id for st in daily_states
            if st.action_type in ['no_show', 'wo', 'leave']
        }

        Appointment = self.env['clinic.schedule.appointment'].sudo()
        p_gen = (getattr(patient, 'gender', '') or '').lower()
        valid_therapists = self.env['clinic.therapist']

        for tid in ranked_ids:
            if tid in absent_ids:
                continue
            therapist = self.env['clinic.therapist'].sudo().browse(tid)
            if not Appointment._is_therapist_eligible_for_clinic_day(
                therapist, clinic.id, target_date, start_day_utc, end_day_utc
            ):
                continue

            t_gen = (therapist.gender or '').lower()
            if p_gen and t_gen:
                if (p_gen in ['m', 'male'] and t_gen in ['f', 'female']) or (
                    p_gen in ['f', 'female'] and t_gen in ['m', 'male']
                ):
                    continue

            valid_therapists |= therapist

        return valid_therapists

    def _find_best_slot_for_date(self, target_date):
        """Finds sticky therapist + open 1-hour slot on target_date, or falls back to Unassigned."""
        self.ensure_one()
        local_tz = pytz.timezone('Asia/Kolkata')
        Appointment = self.env['clinic.schedule.appointment'].sudo()

        start_day_utc = local_tz.localize(datetime.combine(target_date, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end_day_utc = local_tz.localize(datetime.combine(target_date, time.max)).astimezone(pytz.utc).replace(tzinfo=None)

        last_app = Appointment.search([
            ('patient_id', '=', self.patient_id.id),
            ('slot_type', '=', 'patient'),
            ('attendance_state', '!=', 'no_show'),
        ], order='start_datetime desc', limit=1)

        preferred_hour = 10
        if last_app and last_app.start_datetime:
            local_last = pytz.utc.localize(last_app.start_datetime).astimezone(local_tz)
            if 8 <= local_last.hour <= 20:
                preferred_hour = local_last.hour

        sticky_candidates = self._get_sticky_therapist_candidates(target_date, start_day_utc, end_day_utc)

        # Fallback pool for new patients (no completed history) or when sticky staff are full
        daily_states = self.env['clinic.therapist.daily.state'].sudo().search([('target_date', '=', target_date)])
        absent_ids = {st.therapist_id.id for st in daily_states if st.action_type in ['no_show', 'wo', 'leave']}
        p_gen = (getattr(self.patient_id, 'gender', '') or '').lower()

        branch_staff = self.env['clinic.therapist'].sudo().search([
            ('active', '=', True),
            ('state', '=', 'active'),
            ('is_buffer', '=', False),
            ('is_floater_request', '=', False),
            ('vendor_id', '!=', 'SELF'),
            '|', ('base_branch_id', '=', self.clinic_id.id), ('allowed_branch_ids', 'in', self.clinic_id.id),
        ])
        fallback_ranked = []
        for t in branch_staff:
            if t in sticky_candidates or t.id in absent_ids:
                continue
            if not Appointment._is_therapist_eligible_for_clinic_day(t, self.clinic_id.id, target_date, start_day_utc, end_day_utc):
                continue
            t_gen = (t.gender or '').lower()
            if p_gen and t_gen and (
                (p_gen in ['m', 'male'] and t_gen in ['f', 'female']) or
                (p_gen in ['f', 'female'] and t_gen in ['m', 'male'])
            ):
                continue
            load = Appointment.search_count([
                ('therapist_id', '=', t.id),
                ('slot_type', '=', 'patient'),
                ('start_datetime', '>=', start_day_utc),
                ('start_datetime', '<=', end_day_utc),
                ('attendance_state', '!=', 'no_show'),
            ])
            fallback_ranked.append((load, t.id, t))

        fallback_ranked.sort(key=lambda item: (item[0], item[1]))
        candidates = list(sticky_candidates) + [item[2] for item in fallback_ranked]
        candidate_hours = [preferred_hour] + [h for h in range(10, 20) if h != preferred_hour]

        for therapist in candidates:
            busy_apps = Appointment.search([
                ('therapist_id', '=', therapist.id),
                ('start_datetime', '>=', start_day_utc),
                ('start_datetime', '<=', end_day_utc),
                ('attendance_state', '!=', 'no_show'),
            ])
            for hr in candidate_hours:
                slot_start_local = local_tz.localize(datetime.combine(target_date, time(hr, 0)))
                slot_end_local = slot_start_local + timedelta(hours=1)
                slot_start_utc = slot_start_local.astimezone(pytz.utc).replace(tzinfo=None)
                slot_end_utc = slot_end_local.astimezone(pytz.utc).replace(tzinfo=None)

                if not any(a.start_datetime < slot_end_utc and a.end_datetime > slot_start_utc for a in busy_apps):
                    return therapist.id, slot_start_utc, slot_end_utc

        fallback_start_local = local_tz.localize(datetime.combine(target_date, time(preferred_hour, 0)))
        fallback_end_local = fallback_start_local + timedelta(hours=1)
        return (
            False,
            fallback_start_local.astimezone(pytz.utc).replace(tzinfo=None),
            fallback_end_local.astimezone(pytz.utc).replace(tzinfo=None),
        )

    def _cleanup_stale_auto_slots_for_date(self, target_date):
        """Removes untouched auto-slotted appointments if target_date is no longer valid for this patient."""
        Appointment = self.env['clinic.schedule.appointment'].sudo().with_context(bypass_matrix_lock=True)
        local_tz = pytz.timezone('Asia/Kolkata')
        start_day_utc = local_tz.localize(datetime.combine(target_date, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end_day_utc = local_tz.localize(datetime.combine(target_date, time.max)).astimezone(pytz.utc).replace(tzinfo=None)

        for rec in self:
            patient = rec.patient_id
            if not patient:
                continue
            patient.sudo()._compute_active_enrollment_id()
            active_enr = patient.active_enrollment_id
            still_eligible = bool(
                active_enr
                and active_enr.active
                and active_enr.payment_state == 'paid'
                and active_enr.state == 'active'
                and active_enr.enrollment_type != 'self'
                and ((active_enr.total_sessions or 0) - (active_enr.used_sessions or 0)) > 0
                and active_enr._is_date_matching_slotting_days(target_date)
            )
            if not still_eligible:
                stale_apps = Appointment.search([
                    ('patient_id', '=', patient.id),
                    ('slot_type', '=', 'patient'),
                    ('is_auto_slotted', '=', True),
                    ('is_manual_override', '=', False),
                    ('attendance_state', '=', 'scheduled'),
                    ('start_datetime', '>=', start_day_utc),
                    ('start_datetime', '<=', end_day_utc),
                ])
                if stale_apps:
                    stale_apps.unlink()

    def _auto_generate_slot_for_date(self, target_date):
        """Creates a scheduled appointment on target_date using patient.active_enrollment_id therapies & slotting_days."""
        Appointment = self.env['clinic.schedule.appointment'].sudo().with_context(bypass_matrix_lock=True)
        local_tz = pytz.timezone('Asia/Kolkata')
        start_day_utc = local_tz.localize(datetime.combine(target_date, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end_day_utc = local_tz.localize(datetime.combine(target_date, time.max)).astimezone(pytz.utc).replace(tzinfo=None)

        created = Appointment
        processed_patients = set()
        for rec in self:
            patient = rec.patient_id
            if not patient or patient.id in processed_patients:
                continue
            processed_patients.add(patient.id)
            patient.sudo()._compute_active_enrollment_id()
            active_enr = patient.active_enrollment_id
            if not active_enr or active_enr.id != rec.id:
                continue
            if not active_enr.active or active_enr.payment_state != 'paid' or active_enr.state != 'active':
                continue
            if active_enr.enrollment_type == 'self':
                continue
            if not active_enr.clinic_id or patient.patient_status != 'active':
                continue
            # Bypass Day 1: do not auto-slot until initial Day 1 therapy is completed
            if (active_enr.used_sessions or 0) <= 0:
                continue
            if ((active_enr.total_sessions or 0) - (active_enr.used_sessions or 0)) <= 0:
                continue
            if not active_enr._is_date_matching_slotting_days(target_date):
                continue

            # Only auto-slot tomorrow if today's slot (if any) is completed/no-show or its end time has passed
            now_utc = datetime.utcnow()
            today_ist = datetime.now(local_tz).date()
            if target_date > today_ist:
                t_start_utc = local_tz.localize(datetime.combine(today_ist, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
                t_end_utc = local_tz.localize(datetime.combine(today_ist, time.max)).astimezone(pytz.utc).replace(tzinfo=None)
                today_apps = Appointment.search([
                    ('patient_id', '=', rec.patient_id.id),
                    ('slot_type', '=', 'patient'),
                    ('start_datetime', '>=', t_start_utc),
                    ('start_datetime', '<=', t_end_utc),
                ])
                if today_apps and any(
                    a.attendance_state not in ('completed', 'no_show') and a.end_datetime and a.end_datetime > now_utc
                    for a in today_apps
                ):
                    continue

            existing = Appointment.search_count([
                ('patient_id', '=', rec.patient_id.id),
                ('slot_type', '=', 'patient'),
                ('start_datetime', '>=', start_day_utc),
                ('start_datetime', '<=', end_day_utc),
                ('attendance_state', '!=', 'no_show'),
            ])
            if existing:
                continue

            therapist_id, start_utc, end_utc = rec._find_best_slot_for_date(target_date)
            visit_type = rec.enrollment_type if rec.enrollment_type in ['clinic', 'home', 'self'] else 'clinic'

            app = Appointment.create({
                'clinic_id': rec.clinic_id.id,
                'therapist_id': therapist_id,
                'patient_id': rec.patient_id.id,
                'slot_type': 'patient',
                'visit_type': visit_type,
                'attendance_state': 'scheduled',
                'start_datetime': start_utc,
                'end_datetime': end_utc,
                'is_auto_slotted': True,
            })
            if therapist_id:
                app._ensure_therapist_lunch_break(therapist_id, rec.clinic_id.id, target_date)

            rating = rec.patient_id.sticky_therapist_rating
            msg = _(
                "<b>Auto-Slotted from Enrollment:</b> Scheduled for %s (%s)."
            ) % (target_date.strftime('%d %b %Y'), rec.slotting_days or 'Selected Days')
            if therapist_id and rating:
                msg += _(" Sticky Therapist assigned (Rating: %.1f / 5.0).") % rating
            app.message_post(body=msg)
            created |= app

        return created

    def _sync_tomorrow_auto_slot(self):
        """Synchronizes tomorrow's auto-slot (and today's if enrolled today before 7 PM IST)."""
        local_tz = pytz.timezone('Asia/Kolkata')
        now_ist = datetime.now(local_tz)
        today = now_ist.date()
        tomorrow = today + timedelta(days=1)

        if now_ist.hour < 19:
            self._cleanup_stale_auto_slots_for_date(today)
            self._auto_generate_slot_for_date(today)

        self._cleanup_stale_auto_slots_for_date(tomorrow)
        self._auto_generate_slot_for_date(tomorrow)

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        paid_active = records.filtered(lambda r: r.payment_state == 'paid' and r.active)
        if paid_active:
            paid_active._sync_tomorrow_auto_slot()
        return records

    def write(self, vals):
        res = super().write(vals)
        if not self.env.context.get('skip_enr_state_sync') and any(
            k in vals for k in ('used_sessions', 'total_sessions', 'payment_state', 'active')
        ):
            for rec in self:
                rem = (rec.total_sessions or 0) - (rec.used_sessions or 0)
                if (rec.total_sessions or 0) > 0 and rem <= 0 and rec.state != 'completed':
                    rec.with_context(skip_enr_state_sync=True).sudo().write({'state': 'completed'})
                elif rem > 0 and rec.state != 'active':
                    rec.with_context(skip_enr_state_sync=True).sudo().write({'state': 'active'})
            patients = self.mapped('patient_id').sudo()
            if patients:
                patients._compute_active_enrollment_id()
        trigger_fields = {
            'payment_state', 'active', 'state', 'used_sessions', 'enrollment_type',
            'day_everyday', 'day_mon', 'day_tue', 'day_wed',
            'day_thu', 'day_fri', 'day_sat', 'day_sun',
        }
        if trigger_fields & set(vals.keys()):
            self._sync_tomorrow_auto_slot()
        return res

    @api.model
    def _cron_generate_next_day_slots(self):
        """Nightly cron: populates tomorrow's schedule and queues WhatsApp notifications."""
        local_tz = pytz.timezone('Asia/Kolkata')
        tomorrow = datetime.now(local_tz).date() + timedelta(days=1)

        active_patients = self.env['clinic.patient'].sudo().search([
            ('patient_status', '=', 'active'),
            ('active_enrollment_id', '!=', False),
        ])
        active_patients._compute_active_enrollment_id()
        enrollments = active_patients.mapped('active_enrollment_id').filtered(
            lambda e: e and e.payment_state == 'paid' and e.active and e.state == 'active' and e.enrollment_type != 'self' and (e.total_sessions or 0) > 0
        )
        created = enrollments._auto_generate_slot_for_date(tomorrow)

        assigned_created = created.filtered(lambda a: a.therapist_id and a.notification_status == 'pending')
        for app in assigned_created:
            try:
                app._send_slot_notification(trigger_type='booking_confirmation')
            except Exception as e:
                _logger.warning("Auto-slot WhatsApp queue skipped for app %s: %s", app.id, e)

        _logger.info(
            "Next-Day Auto-Slotter Cron (%s): Generated %s appointments (%s WhatsApp queued) from %s active enrollments.",
            tomorrow, len(created), len(assigned_created), len(enrollments)
        )
        return True