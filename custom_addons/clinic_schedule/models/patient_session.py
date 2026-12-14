from odoo import api, models, fields, _
from odoo.exceptions import ValidationError, UserError
from datetime import datetime, time
import pytz
import logging

_logger = logging.getLogger(__name__)


class PatientSession(models.Model):
    _inherit = 'patient.session'


    @api.onchange('session_type')
    def _onchange_session_type_self_therapist(self):
        for rec in self:
            if rec.session_type == 'self':
                self_therapist = self.env['clinic.therapist'].sudo().search([('name', '=ilike', 'Self')], limit=1)
                rec.therapist_id = self_therapist.id
                if 'therapist_name' in rec._fields:
                    rec.therapist_name = self_therapist.name
            elif rec.therapist_id and (rec.therapist_id.vendor_id or '').upper() == 'SELF':
                rec.therapist_id = False
                if 'therapist_name' in rec._fields:
                    rec.therapist_name = False

    def _validate_slotter_gate(self, patient, session_date, session_type=None):
        """Blocks therapy entry unless self-therapy, patient is in slotter, or 1st enrollment therapy."""
        if session_type == 'self' or not patient or not session_date:
            return

        Appointment = self.env['clinic.schedule.appointment'].sudo()
        local_tz = pytz.timezone(self.env.user.tz or 'Asia/Kolkata')
        start_local = local_tz.localize(datetime.combine(session_date, time.min))
        end_local = local_tz.localize(datetime.combine(session_date, time.max))
        start_utc = start_local.astimezone(pytz.utc).replace(tzinfo=None)
        end_utc = end_local.astimezone(pytz.utc).replace(tzinfo=None)

        has_assigned_slot = Appointment.search_count([
            ('patient_id', '=', patient.id),
            ('slot_type', '=', 'patient'),
            ('therapist_id', '!=', False),
            ('start_datetime', '>=', start_utc),
            ('start_datetime', '<=', end_utc),
            ('attendance_state', '!=', 'no_show'),
        ])
        if has_assigned_slot:
            return

        # Bypass Day 1: allow 1st therapy of the patient's active enrollment without a pre-existing slot
        patient.sudo()._compute_active_enrollment_id()
        enrollment = patient.active_enrollment_id
        if enrollment and (enrollment.used_sessions or 0) == 0 and (enrollment.total_sessions or 0) > 0:
            return

        raise UserError(_(
            "Slotter Gate Blocked: %s does not have an assigned therapist slot in the Clinic Slotter for %s. "
            "Please ask the Clinic Admin to slot and assign a therapist on the schedule board first."
        ) % (patient.name, session_date.strftime('%d-%m-%Y')))

    def _sync_matrix_completion(self):
        """Automatically marks corresponding matrix slot as completed when doctor creates session."""
        Appointment = self.env['clinic.schedule.appointment'].sudo()
        local_tz = pytz.timezone(self.env.user.tz or 'Asia/Kolkata')

        for rec in self:
            if rec.session_type == 'self' or not rec.patient_id or not rec.session_date:
                continue

            start_local = local_tz.localize(datetime.combine(rec.session_date, time.min))
            end_local = local_tz.localize(datetime.combine(rec.session_date, time.max))
            start_utc = start_local.astimezone(pytz.utc).replace(tzinfo=None)
            end_utc = end_local.astimezone(pytz.utc).replace(tzinfo=None)

            domain = [
                ('patient_id', '=', rec.patient_id.id),
                ('slot_type', '=', 'patient'),
                ('start_datetime', '>=', start_utc),
                ('start_datetime', '<=', end_utc),
                ('attendance_state', '!=', 'no_show')
            ]

            apps = Appointment.search(domain, order='attendance_state desc, start_datetime asc')
            target_app = apps.filtered(lambda a: a.attendance_state != 'completed')[:1] or apps[:1]

            if target_app:
                mismatch = bool(
                    rec.therapist_id and target_app.therapist_id and rec.therapist_id.id != target_app.therapist_id.id)
                vals = {
                    'attendance_state': 'completed',
                    'actual_therapist_id': rec.therapist_id.id if rec.therapist_id else False,
                    'is_therapist_mismatch': mismatch,
                    'manual_completion_user_id': False
                }

                if not target_app.therapist_id and rec.therapist_id:
                    vals['therapist_id'] = rec.therapist_id.id

                try:
                    target_app.with_context(bypass_matrix_lock=True).write(vals)
                except Exception as e:
                    _logger.warning(f"Matrix sync aborted to protect doctor workflow: {e}")

    @api.model_create_multi
    def create(self, vals_list):
        self_therapist = None
        for vals in vals_list:
            if vals.get('session_type') == 'self':
                if not self_therapist:
                    self_therapist = self.env['clinic.therapist'].sudo().search([('name', '=ilike', 'Self')], limit=1)
                vals['therapist_id'] = self_therapist.id
                if 'therapist_name' in self._fields:
                    vals['therapist_name'] = self_therapist.name
                continue

            patient_id = vals.get('patient_id') or self.env.context.get('default_patient_id')
            session_date = vals.get('session_date') or self._ist_date()
            if isinstance(session_date, str):
                session_date = fields.Date.from_string(session_date)
            if patient_id:
                patient = self.env['clinic.patient'].sudo().browse(patient_id)
                self._validate_slotter_gate(patient, session_date, session_type=vals.get('session_type'))

        records = super().create(vals_list)
        non_self_records = records.filtered(lambda r: r.session_type != 'self')
        non_self_records._sync_matrix_completion()

        patients = non_self_records.mapped('patient_id').sudo()
        if patients:
            patients._compute_sticky_therapist()

        all_patients = records.mapped('patient_id').sudo()
        if all_patients:
            all_patients._compute_active_enrollment_id()
            active_enrs = all_patients.mapped('active_enrollment_id').filtered(
                lambda e: e and e.payment_state == 'paid' and e.active and e.state == 'active'
            )
            if active_enrs:
                active_enrs._sync_tomorrow_auto_slot()
        return records

    def write(self, vals):
        if vals.get('session_type') == 'self':
            self_therapist = self.env['clinic.therapist'].sudo().search([('name', '=ilike', 'Self')], limit=1)
            vals = dict(vals, therapist_id=self_therapist.id)
            if 'therapist_name' in self._fields:
                vals['therapist_name'] = self_therapist.name

        res = super().write(vals)
        non_self = self.filtered(lambda r: r.session_type != 'self')
        if non_self and ('therapist_id' in vals or 'session_date' in vals or 'patient_id' in vals):
            non_self._sync_matrix_completion()
            non_self.mapped('patient_id').sudo()._compute_sticky_therapist()
        return res
