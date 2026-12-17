from datetime import datetime, timedelta
import pytz
import logging
from odoo import models, fields, api, _
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

class ClinicScheduleAppointment(models.Model):
    _inherit = 'clinic.schedule.appointment'

    notification_status = fields.Selection(
        selection_add=[
            ('reschedule_requested', 'Reschedule Requested'),
            ('rescheduled_done', 'Successfully Rescheduled'),
        ],
        ondelete={'reschedule_requested': 'set default', 'rescheduled_done': 'set default'}
    )

    # Dedicated section & KPI tracking field
    wa_response_status = fields.Selection([
        ('confirmed', 'Confirmed'),
        ('reschedule_requested', 'Reschedule Requested'),
        ('rescheduled_done', 'Successfully Rescheduled'),
        ('cancelled', 'Cancelled'),
    ], string='WhatsApp Status', index=True, tracking=True)

    attendance_state = fields.Selection(
        selection_add=[('cancelled', 'Cancelled')],
        ondelete={'cancelled': 'set default'},
    )
    booking_source = fields.Selection([
        ('manual', 'Matrix / Manual'),
        ('whatsapp_self', 'WhatsApp Self-Booked'),
        ('whatsapp_reschedule', 'WhatsApp Rescheduled'),
        ('carry_forward', 'Carry Forward'),
        ('auto_slotter', 'Auto-Slotter'),
    ], string='Booking Source', default='manual', index=True, tracking=True)
    cancellation_reason = fields.Selection([
        ('preferred_therapist_unavailable', 'Preferred Therapist Unavailable'),
        ('patient_cancelled_wa', 'Cancelled by Patient (WhatsApp)'),
        ('therapist_absent', 'Therapist Absent / Leave / WO'),
        ('admin_cancelled', 'Cancelled by Clinic Admin'),
        ('other', 'Other'),
    ], string='Cancellation Reason', index=True, tracking=True)
    cancelled_at = fields.Datetime(string='Cancelled At', readonly=True)
    preferred_therapist_id = fields.Many2one('clinic.therapist', string='Preferred Sticky Therapist', readonly=True)

    reschedule_requested_at = fields.Datetime(string='Reschedule Requested At', readonly=True)
    rescheduled_at = fields.Datetime(string='Rescheduled At', readonly=True)

    def write(self, vals):
        tracked = {'therapist_id', 'start_datetime', 'end_datetime', 'attendance_state', 'clinic_id', 'slot_type'}
        before = {}
        if any(k in vals for k in tracked):
            for rec in self:
                before[rec.id] = {
                    'clinic_id': rec.clinic_id.id,
                    'patient_id': rec.patient_id.id,
                    'therapist_id': rec.therapist_id.id,
                    'start_datetime': rec.start_datetime,
                    'attendance_state': rec.attendance_state,
                }
        res = super().write(vals)
        if before and 'clinic.schedule.change.log' in self.env:
            Log = self.env['clinic.schedule.change.log'].sudo()
            for rec in self:
                old = before.get(rec.id)
                if not old:
                    continue
                if 'therapist_id' in vals and old['therapist_id'] != rec.therapist_id.id:
                    Log.create({
                        'appointment_id': rec.id,
                        'clinic_id': rec.clinic_id.id or old['clinic_id'],
                        'patient_id': rec.patient_id.id or old['patient_id'],
                        'event_type': 'therapist_changed',
                        'old_therapist_id': old['therapist_id'] or False,
                        'new_therapist_id': rec.therapist_id.id or False,
                        'old_start': old['start_datetime'],
                        'new_start': rec.start_datetime,
                        'reason': vals.get('cancellation_reason') or 'Therapist reassigned',
                    })
                if 'start_datetime' in vals and old['start_datetime'] != rec.start_datetime:
                    Log.create({
                        'appointment_id': rec.id,
                        'clinic_id': rec.clinic_id.id or old['clinic_id'],
                        'patient_id': rec.patient_id.id or old['patient_id'],
                        'event_type': 'time_changed',
                        'old_therapist_id': old['therapist_id'] or False,
                        'new_therapist_id': rec.therapist_id.id or False,
                        'old_start': old['start_datetime'],
                        'new_start': rec.start_datetime,
                        'reason': 'Slot timing updated',
                    })
                if 'attendance_state' in vals and old['attendance_state'] != rec.attendance_state:
                    ev = 'cancelled' if rec.attendance_state == 'cancelled' else 'status_changed'
                    Log.create({
                        'appointment_id': rec.id,
                        'clinic_id': rec.clinic_id.id or old['clinic_id'],
                        'patient_id': rec.patient_id.id or old['patient_id'],
                        'event_type': ev,
                        'old_therapist_id': old['therapist_id'] or False,
                        'new_therapist_id': rec.therapist_id.id or False,
                        'old_start': old['start_datetime'],
                        'new_start': rec.start_datetime,
                        'old_state': old['attendance_state'],
                        'new_state': rec.attendance_state,
                        'reason': dict(self._fields['cancellation_reason'].selection).get(rec.cancellation_reason, '') if rec.cancellation_reason else f"{old['attendance_state']} -> {rec.attendance_state}",
                    })
        return res

    def action_mark_rescheduled(self):
        """Allows reception staff to resolve a reschedule request after phone follow-up."""
        for rec in self:
            rec.with_context(bypass_matrix_lock=True, bypass_notification_reset=True).write({
                'wa_response_status': 'rescheduled_done',
                'notification_status': 'rescheduled_done',
                'rescheduled_at': fields.Datetime.now(),
            })
            rec.message_post(body=_(
                "<b>Reschedule Resolved:</b> Staff coordinated with patient and marked slot as successfully rescheduled."
            ))
        return True

    def action_resend_appointment_whatsapp(self):
        """Re-dispatches updated appointment details and marks the reschedule as completed."""
        self.ensure_one()
        template = self.env['whatsapp.template'].sudo().search([
            ('model', '=', self._name),
            ('active', '=', True)
        ], limit=1)
        if not template:
            template = self.env.ref('clinic_whatsapp.whatsapp_template_therapy_comm', raise_if_not_found=False)
        if not template:
            raise UserError(_("No active WhatsApp template found for Clinic Appointments."))

        # Re-dispatch with updated slot details
        created_queue = template.sudo().send_messages(self)
        if created_queue:
            self.with_context(bypass_matrix_lock=True, bypass_notification_reset=True).write({
                'notification_status': 'wa_delivered',
                'wa_response_status': 'rescheduled_done',
                'rescheduled_at': fields.Datetime.now(),
            })
            self.message_post(body=_(
                "<b>WhatsApp Updated Confirmation Sent:</b> New slot details dispatched to patient. Reschedule marked as resolved."
            ))
            return {
                'type': 'ir.actions.client',
                'tag': 'display_notification',
                'params': {
                    'title': _('Notification Dispatched'),
                    'message': _('Updated appointment details sent to patient via WhatsApp.'),
                    'type': 'success',
                }
            }
        return False
    @api.model
    def _get_strict_gender_therapists(self, clinic, patient, target_date):
        """Returns same-gender therapists actively on this clinic's matrix (syncs Remove from Branch Matrix & absent states)."""
        p_gender = (getattr(patient, 'gender', '') or '').strip().lower()
        gender_map = {'male': 'm', 'm': 'm', 'female': 'f', 'f': 'f'}
        t_gender = gender_map.get(p_gender)
        if not t_gender:
            return self.env['clinic.therapist'].sudo()

        Therapist = self.env['clinic.therapist'].sudo()
        dom = [('gender', '=', t_gender)]
        if 'active' in Therapist._fields:
            dom.append(('active', '=', True))
        if 'state' in Therapist._fields:
            dom.append(('state', '!=', 'offboarded'))
        if 'designation' in Therapist._fields:
            dom.append(('designation', '!=', 'hv'))
        if 'is_floater_request' in Therapist._fields:
            dom.append(('is_floater_request', '=', False))

        local_tz = pytz.timezone('Asia/Kolkata')
        day_start = local_tz.localize(datetime.combine(target_date, datetime.min.time())).astimezone(pytz.utc).replace(tzinfo=None)
        day_end = local_tz.localize(datetime.combine(target_date, datetime.max.time())).astimezone(pytz.utc).replace(tzinfo=None)

        # Sync with get_matrix_data & action_remove_therapist_from_board:
        # A therapist is on this branch matrix if clinic.id is in allowed_branch_ids OR they already hold a slot here on target_date.
        scheduled_tids = self.sudo().search([
            ('clinic_id', '=', clinic.id),
            ('therapist_id', '!=', False),
            ('start_datetime', '<', day_end),
            ('end_datetime', '>', day_start),
        ]).mapped('therapist_id').ids

        matrix_clauses = [('id', 'in', scheduled_tids)]
        if 'allowed_branch_ids' in Therapist._fields:
            matrix_clauses.append(('allowed_branch_ids', 'in', [clinic.id]))
        else:
            matrix_clauses.extend([('clinic_id', '=', clinic.id), ('base_branch_id', '=', clinic.id)])

        matrix_dom = ['|'] * (len(matrix_clauses) - 1) + matrix_clauses if len(matrix_clauses) > 1 else matrix_clauses
        therapists = Therapist.search(dom + matrix_dom)

        # Keep therapists deployed to another branch today pinned there
        deployed_away_ids = set()
        for t in therapists:
            cur_b = getattr(t, 'current_branch_id', False)
            if cur_b and cur_b.id != clinic.id:
                deployed_away_ids.add(t.id)

        other_clinic_tids = set(self.sudo().search([
            ('clinic_id', '!=', clinic.id),
            ('therapist_id', 'in', therapists.ids),
            ('start_datetime', '<', day_end),
            ('end_datetime', '>', day_start),
            ('attendance_state', 'not in', ('no_show', 'cancelled')),
        ]).mapped('therapist_id').ids)
        deployed_away_ids |= other_clinic_tids

        # Exclude therapists marked No Show, Week Off (WO), or On Leave in clinic.therapist.daily.state
        absent_ids = set()
        if 'clinic.therapist.daily.state' in self.env:
            daily_states = self.env['clinic.therapist.daily.state'].sudo().search([
                ('therapist_id', 'in', therapists.ids),
                ('target_date', '=', target_date),
                ('action_type', 'in', ['no_show', 'wo', 'leave']),
            ])
            absent_ids |= set(daily_states.mapped('therapist_id').ids)

        # Exclude therapists with full-day leave/wo/training/blocked slots on target_date
        unavail = self.sudo().search([
            ('clinic_id', '=', clinic.id),
            ('therapist_id', 'in', therapists.ids),
            ('slot_type', 'in', ('leave', 'wo', 'training', 'blocked')),
            ('start_datetime', '<=', day_end),
            ('end_datetime', '>=', day_start),
        ])
        absent_ids |= set(unavail.mapped('therapist_id').ids)

        excluded_ids = deployed_away_ids | absent_ids
        return therapists.filtered(lambda t: t.id not in excluded_ids)

    @api.model
    def _get_preferred_sticky_therapist(self, clinic, patient):
        """Side-effect-free lookup of patient's 5/5 preferred sticky therapist (rating >= 4.5)."""
        if not patient:
            return self.env['clinic.therapist'].sudo()
        patient = patient.sudo()
        sticky_t = getattr(patient, 'sticky_therapist_id', False)
        rating = float(getattr(patient, 'sticky_therapist_rating', 0.0) or 0.0)
        if sticky_t and sticky_t.exists() and rating >= 4.5:
            p_gender = (getattr(patient, 'gender', '') or '').strip().lower()
            gender_map = {'male': 'm', 'm': 'm', 'female': 'f', 'f': 'f'}
            req_g = gender_map.get(p_gender)
            if not req_g or sticky_t.gender == req_g:
                return sticky_t
        return self.env['clinic.therapist'].sudo()

    @api.model
    def _get_therapist_shift_bounds(self, therapist, default_open_hr, default_close_hr):
        """Returns (start_hour, end_hour) respecting therapist shift fields if configured."""
        s_hr, e_hr = int(default_open_hr), int(default_close_hr)
        for start_f, end_f in (('shift_start', 'shift_end'), ('shift_start_hour', 'shift_end_hour')):
            if start_f in therapist._fields and end_f in therapist._fields:
                sv = getattr(therapist, start_f, 0) or 0
                ev = getattr(therapist, end_f, 0) or 0
                if sv and ev and int(ev) > int(sv):
                    return max(s_hr, int(sv)), min(e_hr, int(ev))
        return s_hr, e_hr

    @api.model
    def _get_therapist_specific_open_slots(self, clinic, patient, target_date, therapist_id=None, exclude_hour=None):
        """Returns [(hour_int, 'HH:MM AM - HH:MM PM', therapist_id, therapist_name)] respecting shift hours, late arrival & lunch/blocked slots."""
        therapists = self._get_strict_gender_therapists(clinic, patient, target_date)
        if therapist_id:
            therapists = therapists.filtered(lambda t: t.id == int(therapist_id))
        if not therapists:
            return []

        open_hr = int(getattr(clinic, 'opening_hour', 10) or 10)
        close_hr = int(getattr(clinic, 'closing_hour', 20) or 20)
        if close_hr <= open_hr:
            open_hr, close_hr = 10, 20

        local_tz = pytz.timezone('Asia/Kolkata')
        day_start_utc = local_tz.localize(datetime.combine(target_date, datetime.min.time())).astimezone(pytz.utc).replace(tzinfo=None)
        day_end_utc = local_tz.localize(datetime.combine(target_date, datetime.max.time())).astimezone(pytz.utc).replace(tzinfo=None)

        # Includes patient, lunch, blocked, training, leave, wo slots so lunch breaks & blocks are never double-booked
        busy_apps = self.sudo().search([
            ('clinic_id', '=', clinic.id),
            ('therapist_id', 'in', therapists.ids),
            ('start_datetime', '<', day_end_utc),
            ('end_datetime', '>', day_start_utc),
            ('attendance_state', 'not in', ('no_show', 'cancelled')),
        ])

        late_arrival_map = {}
        if 'clinic.therapist.daily.state' in self.env:
            late_states = self.env['clinic.therapist.daily.state'].sudo().search([
                ('therapist_id', 'in', therapists.ids),
                ('target_date', '=', target_date),
                ('action_type', '=', 'late'),
            ])
            for st in late_states:
                if st.expected_hour:
                    late_arrival_map[st.therapist_id.id] = int(st.expected_hour)

        sticky_t = self._get_preferred_sticky_therapist(clinic, patient)
        sticky_tid = sticky_t.id if sticky_t else False
        ordered_therapists = therapists.sorted(key=lambda t: (0 if t.id == sticky_tid else 1, t.name or '', t.id))

        results = []
        for t in ordered_therapists:
            t_busy = busy_apps.filtered(lambda a: a.therapist_id.id == t.id)
            t_open, t_close = self._get_therapist_shift_bounds(t, open_hr, close_hr)
            if t.id in late_arrival_map:
                t_open = max(t_open, late_arrival_map[t.id])
            for hr in range(t_open, t_close):
                if exclude_hour is not None and hr == int(exclude_hour):
                    continue
                slot_start_local = local_tz.localize(datetime.combine(target_date, datetime.min.time()).replace(hour=hr, minute=0))
                slot_end_local = slot_start_local + timedelta(hours=1)
                s_utc = slot_start_local.astimezone(pytz.utc).replace(tzinfo=None)
                e_utc = slot_end_local.astimezone(pytz.utc).replace(tzinfo=None)

                conflict = t_busy.filtered(lambda a: a.start_datetime < e_utc and a.end_datetime > s_utc)
                if not conflict:
                    lbl = f"{slot_start_local.strftime('%I:%M %p')} - {slot_end_local.strftime('%I:%M %p')}"
                    results.append((hr, lbl, t.id, t.name))
        return results

    @api.model
    def _get_clinic_open_slots_for_patient(self, clinic, patient, target_date, exclude_hour=None):
        """Returns [(hour_int, 'HH:MM AM - HH:MM PM', therapist_id)] deduplicated by hour with sticky therapist priority."""
        detailed = self._get_therapist_specific_open_slots(clinic, patient, target_date, exclude_hour=exclude_hour)
        by_hr = {}
        for hr, lbl, tid, _tname in detailed:
            if hr not in by_hr:
                by_hr[hr] = (hr, lbl, tid)
        return [by_hr[h] for h in sorted(by_hr.keys())]

    @api.model
    def _reschedule_patient_slot(self, app, new_hour, therapist_id=None):
        """Moves an existing appointment to new_hour under a transaction advisory lock to prevent double-booking."""
        app = app.sudo()
        if not app.exists() or not app.clinic_id or not app.patient_id:
            return False

        local_tz = pytz.timezone('Asia/Kolkata')
        cur_local = pytz.utc.localize(app.start_datetime).astimezone(local_tz)
        target_date = cur_local.date()

        self.env.cr.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (int(app.clinic_id.id), int(target_date.toordinal() * 100 + int(new_hour))),
        )

        detailed_slots = self._get_therapist_specific_open_slots(
            app.clinic_id, app.patient_id, target_date,
            therapist_id=therapist_id, exclude_hour=cur_local.hour
        )
        match = next((s for s in detailed_slots if s[0] == int(new_hour)), None)
        if not match:
            return False

        new_start_local = local_tz.localize(datetime.combine(target_date, datetime.min.time()).replace(hour=int(new_hour), minute=0))
        new_end_local = new_start_local + timedelta(hours=1)
        new_s_utc = new_start_local.astimezone(pytz.utc).replace(tzinfo=None)
        new_e_utc = new_end_local.astimezone(pytz.utc).replace(tzinfo=None)

        app.with_context(bypass_matrix_lock=True, bypass_notification_reset=True).write({
            'therapist_id': match[2],
            'start_datetime': new_s_utc,
            'end_datetime': new_e_utc,
            'is_manual_override': True,
            'wa_response_status': 'confirmed',
            'notification_status': 'wa_delivered',
            'booking_source': 'whatsapp_reschedule',
        })
        app.message_post(body=f"<b>Rescheduled via WhatsApp:</b> Patient moved session to {match[1]} with {match[3]}.")

        if 'clinic.schedule.reschedule.request' in self.env:
            reqs = self.env['clinic.schedule.reschedule.request'].sudo().search([
                ('appointment_id', '=', app.id),
                ('state', 'in', ('pending', 'open', 'draft')),
            ])
            if reqs:
                done_state = 'approved' if 'approved' in dict(reqs._fields['state'].selection) else 'done'
                reqs.write({'state': done_state})
        return app

    @api.model
    def _cancel_patient_slot_via_whatsapp(self, app, reason='preferred_therapist_unavailable', preferred_therapist=False):
        """Marks appointment as cancelled with structured reason so it stays reportable in Odoo & Metabase."""
        app = app.sudo()
        if not app.exists():
            return False
        vals = {
            'attendance_state': 'cancelled',
            'wa_response_status': 'cancelled',
            'cancellation_reason': reason,
            'cancelled_at': fields.Datetime.now(),
        }
        if preferred_therapist:
            vals['preferred_therapist_id'] = preferred_therapist.id
        app.with_context(bypass_matrix_lock=True, bypass_notification_reset=True).write(vals)
        app.message_post(body="<b>Cancelled via WhatsApp:</b> Patient chose Cancel Therapy because preferred therapist was unavailable.")
        return True

    @api.model
    def _book_patient_self_slot(self, clinic, patient, target_date, slot_hour, therapist_id=None):
        """Creates a confirmed appointment under a transaction advisory lock so concurrent taps never double-book."""
        import pytz
        from datetime import datetime, timedelta, time

        self.env.cr.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            (int(clinic.id), int(target_date.toordinal() * 100 + int(slot_hour))),
        )

        local_tz = pytz.timezone('Asia/Kolkata')
        start_day_utc = local_tz.localize(datetime.combine(target_date, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end_day_utc = local_tz.localize(datetime.combine(target_date, time.max)).astimezone(pytz.utc).replace(tzinfo=None)

        existing = self.sudo().search([
            ('patient_id', '=', patient.id),
            ('slot_type', '=', 'patient'),
            ('start_datetime', '>=', start_day_utc),
            ('start_datetime', '<=', end_day_utc),
            ('attendance_state', 'not in', ('no_show', 'cancelled')),
        ], limit=1)
        if existing:
            return existing

        detailed_slots = self._get_therapist_specific_open_slots(
            clinic, patient, target_date, therapist_id=therapist_id
        )
        match = next((item for item in detailed_slots if item[0] == int(slot_hour)), None)
        if not match:
            return False

        _, slot_lbl, chosen_tid, chosen_tname = match
        s_local = local_tz.localize(datetime.combine(target_date, time(int(slot_hour), 0)))
        e_local = s_local + timedelta(hours=1)
        s_utc = s_local.astimezone(pytz.utc).replace(tzinfo=None)
        e_utc = e_local.astimezone(pytz.utc).replace(tzinfo=None)

        enr = self.env['patient.enrollment'].sudo().search([
            ('patient_id', '=', patient.id),
            ('clinic_id', '=', clinic.id),
            ('payment_state', '=', 'paid'),
            ('active', '=', True),
            ('state', '=', 'active'),
        ], limit=1)
        visit_type = enr.enrollment_type if enr and enr.enrollment_type in ['clinic', 'home', 'self'] else 'clinic'

        sticky_t = self._get_preferred_sticky_therapist(clinic, patient)
        app = self.sudo().with_context(bypass_matrix_lock=True).create({
            'clinic_id': clinic.id,
            'therapist_id': chosen_tid,
            'patient_id': patient.id,
            'slot_type': 'patient',
            'visit_type': visit_type,
            'attendance_state': 'scheduled',
            'wa_response_status': 'confirmed',
            'notification_status': 'wa_delivered',
            'booking_source': 'whatsapp_self',
            'preferred_therapist_id': sticky_t.id if sticky_t else False,
            'start_datetime': s_utc,
            'end_datetime': e_utc,
        })
        if 'clinic.schedule.change.log' in self.env:
            self.env['clinic.schedule.change.log'].sudo().create({
                'appointment_id': app.id,
                'clinic_id': clinic.id,
                'patient_id': patient.id,
                'event_type': 'booked_whatsapp',
                'new_therapist_id': chosen_tid,
                'preferred_therapist_id': sticky_t.id if sticky_t else False,
                'new_start': s_utc,
                'reason': 'Self-booked via WhatsApp',
            })
        if hasattr(app, '_ensure_therapist_lunch_break'):
            app._ensure_therapist_lunch_break(chosen_tid, clinic.id, target_date)
        app.message_post(body=f"<b>Self-Booked via WhatsApp:</b> Patient selected {slot_lbl} with {chosen_tname}.")
        return app

    @api.model
    def _dispatch_unscheduled_patients_for_clinics(self, clinic_ids=None, target_date=None):
        """Dispatches unscheduled notices for active patients with remaining sessions lacking a slot on target_date."""
        import json, pytz
        from datetime import datetime, timedelta, time

        local_tz = pytz.timezone('Asia/Kolkata')
        if target_date:
            target_date_obj = fields.Date.from_string(target_date) if isinstance(target_date, str) else target_date
        else:
            target_date_obj = datetime.now(local_tz).date() + timedelta(days=1)

        start_utc = local_tz.localize(datetime.combine(target_date_obj, time.min)).astimezone(pytz.utc).replace(tzinfo=None)
        end_utc = local_tz.localize(datetime.combine(target_date_obj, time.max)).astimezone(pytz.utc).replace(tzinfo=None)

        sched_dom = [
            ('slot_type', '=', 'patient'),
            ('start_datetime', '>=', start_utc),
            ('start_datetime', '<=', end_utc),
            ('attendance_state', '!=', 'no_show'),
            ('patient_id', '!=', False),
        ]
        if clinic_ids:
            sched_dom.append(('clinic_id', 'in', list(clinic_ids)))
        scheduled_pids = set(self.sudo().search(sched_dom).mapped('patient_id').ids)

        enr_dom = [
            ('payment_state', '=', 'paid'),
            ('active', '=', True),
            ('state', '=', 'active'),
            ('enrollment_type', 'in', ['clinic', 'home']),
            ('total_sessions', '>', 0),
        ]
        if clinic_ids:
            enr_dom += ['|', ('clinic_id', 'in', list(clinic_ids)), ('patient_id.clinic_id', 'in', list(clinic_ids))]
        enrollments = self.env['patient.enrollment'].sudo().search(enr_dom)

        Queue = self.env['whatsapp.message.queue'].sudo()
        tmpl = self.env['whatsapp.template'].sudo().search([
            ('meta_template_name', '=', 'therapy_unscheduled_book_now'),
            ('active', '=', True),
        ], limit=1)
        if not tmpl:
            tmpl = self.env.ref('clinic_whatsapp.whatsapp_template_unscheduled_notice', raise_if_not_found=False)

        notified_pids = set()
        created_queues = Queue
        for enr in enrollments:
            patient = enr.patient_id
            if not patient or patient.id in scheduled_pids or patient.id in notified_pids:
                continue
            if getattr(patient, 'patient_status', 'active') != 'active' or (enr.total_sessions - (enr.used_sessions or 0)) <= 0:
                continue
            phone = (
                getattr(patient, 'phone', False)
                or getattr(patient, 'mobile', False)
                or (getattr(patient, 'partner_id', False) and (patient.partner_id.mobile or patient.partner_id.phone))
            )
            digits_only = ''.join(ch for ch in str(phone) if ch.isdigit())
            if len(digits_only) < 10 or len(set(digits_only[-10:])) == 1:
                continue

            clinic = enr.clinic_id or patient.clinic_id
            if not clinic or (clinic_ids and clinic.id not in clinic_ids):
                continue

            # Deduplicate once per patient per 18h window
            already_sent = Queue.search_count([
                ('meta_template_name', '=', 'therapy_unscheduled_book_now'),
                ('res_model', '=', 'clinic.patient'),
                ('res_id', '=', patient.id),
                ('state', 'in', ('pending', 'sent', 'delivered', 'read')),
                ('create_date', '>=', fields.Datetime.to_string(datetime.utcnow() - timedelta(hours=18))),
            ])
            if already_sent:
                notified_pids.add(patient.id)
                continue

            sender_id = tmpl._resolve_sender_phone_id(clinic) if tmpl else '1395062320356609'
            helpline = clinic.get_helpline_display()
            one_line_msg = f"Your therapy for tomorrow is not scheduled. To book slot call: {helpline} or click the book now button below"

            q = Queue.create({
                'template_id': tmpl.id if tmpl else False,
                'meta_template_name': 'therapy_unscheduled_book_now',
                'language_code': (tmpl.language_code if tmpl and tmpl.language_code else 'en'),
                'phone_number_id': sender_id,
                'clinic_id': clinic.id,
                'patient_name': patient.name or 'Patient',
                'phone': str(phone),
                'message_body': one_line_msg,
                'params_json': json.dumps({'body_params': [helpline]}),
                'res_model': 'clinic.patient',
                'res_id': patient.id,
                'state': 'pending',
                'scheduled_send_datetime': fields.Datetime.now(),
            })
            created_queues |= q
            notified_pids.add(patient.id)

        if created_queues:
            Queue.process_message_queue(batch_size=len(created_queues), records=created_queues)
        _logger.info("Unscheduled Notice Dispatch (%s): Dispatched %s WhatsApp notices.", target_date_obj, len(created_queues))
        return len(created_queues)

    def _cron_notify_unscheduled_patients(self):
        """Runs daily unscheduled-tomorrow WhatsApp notification only for locked clinics."""
        import pytz
        from datetime import datetime, timedelta

        ist = pytz.timezone('Asia/Kolkata')
        tomorrow_ist = datetime.now(ist).date() + timedelta(days=1)

        locks = self.env['clinic.schedule.lock'].sudo().search([
            ('target_date', '=', tomorrow_ist),
            ('is_locked', '=', True),
        ])
        locked_clinic_ids = locks.mapped('clinic_id').ids
        if not locked_clinic_ids:
            return 0
        return self._dispatch_unscheduled_patients_for_clinics(locked_clinic_ids, tomorrow_ist)


class ClinicScheduleChangeLog(models.Model):
    _name = 'clinic.schedule.change.log'
    _description = 'Therapy Slot & Therapist Change Audit Log'
    _order = 'id desc'

    appointment_id = fields.Many2one('clinic.schedule.appointment', string='Appointment', ondelete='set null', index=True)
    clinic_id = fields.Many2one('clinic.clinic', string='Clinic', required=True, index=True)
    patient_id = fields.Many2one('clinic.patient', string='Patient', index=True)
    target_date = fields.Date(string='Therapy Date', default=fields.Date.context_today, index=True)
    event_type = fields.Selection([
        ('booked_whatsapp', 'Booked via WhatsApp'),
        ('therapist_changed', 'Therapist Changed'),
        ('time_changed', 'Time Changed'),
        ('status_changed', 'Status Changed'),
        ('cancelled', 'Therapy Cancelled'),
        ('cancelled_unscheduled_unavailable', 'Cancelled (Preferred Therapist Unavailable)'),
    ], string='Event Type', required=True, index=True)
    old_therapist_id = fields.Many2one('clinic.therapist', string='Previous Therapist')
    new_therapist_id = fields.Many2one('clinic.therapist', string='New Therapist')
    preferred_therapist_id = fields.Many2one('clinic.therapist', string='Preferred Therapist')
    old_start = fields.Datetime(string='Previous Start')
    new_start = fields.Datetime(string='New Start')
    old_state = fields.Char(string='Previous Status')
    new_state = fields.Char(string='New Status')
    reason = fields.Char(string='Details / Reason')
    changed_by_id = fields.Many2one('res.users', string='Changed By', default=lambda self: self.env.user)
