from odoo import fields
import json
import logging
import re
import requests
from odoo import fields, http
from odoo.http import request

_logger = logging.getLogger(__name__)
_PROCESSED_WAMIDS = set()


def _normalize_phone(phone_str):
    """Extracts last 10 digits for matching Indian phone numbers."""
    digits = re.sub(r'\D', '', phone_str or '')
    return digits[-10:] if len(digits) >= 10 else digits


def _send_whatsapp_session_text(env, phone_number_id, to_phone, text_message):
    """Sends a free-form text message within the 24-hr service window via Meta Cloud API."""
    ICP = env['ir.config_parameter'].sudo()
    api_url = (ICP.get_param('clinic_whatsapp.api_url') or 'https://graph.facebook.com/v26.0').rstrip('/')
    token = (ICP.get_param('clinic_whatsapp.api_key') or '').strip()

    if not token or not phone_number_id:
        _logger.warning("WhatsApp session send aborted: missing token or sender phone_number_id")
        return False

    clean_digits = re.sub(r'\D', '', to_phone or '')
    formatted_phone = f"91{clean_digits[-10:]}" if len(clean_digits) >= 10 else clean_digits

    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": formatted_phone,
        "type": "text",
        "text": {"body": text_message}
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    try:
        res = requests.post(f"{api_url}/{phone_number_id}/messages", json=payload, headers=headers, timeout=10)
        resp_json = res.json() if res.content else {}
        ok = res.status_code in (200, 201) and bool(resp_json.get('messages'))
        wamid = resp_json.get('messages', [{}])[0].get('id') if ok else False
        err = '' if ok else resp_json.get('error', {}).get('message', res.text[:300])
        env['whatsapp.message.queue'].sudo().create({
            'meta_template_name': 'session_reply',
            'phone_number_id': phone_number_id,
            'patient_name': formatted_phone,
            'phone': formatted_phone,
            'message_body': text_message,
            'wamid': wamid,
            'response_json': res.text,
            'error_message': err or False,
            'state': 'sent' if ok else 'error',
        })
        return ok
    except Exception as e:
        _logger.exception("Failed session text dispatch: %s", str(e))
        return False





def _send_whatsapp_interactive_list(env, phone_number_id, to_phone, body_text, button_label, section_title, rows, patient=False, clinic=False, sections=None):
    """Sends an interactive WhatsApp List Message (max 10 rows total across sections, title <= 24 chars)."""
    ICP = env['ir.config_parameter'].sudo()
    api_url = (ICP.get_param('clinic_whatsapp.api_url') or 'https://graph.facebook.com/v26.0').rstrip('/')
    token = (ICP.get_param('clinic_whatsapp.api_key') or '').strip()

    if not token or not phone_number_id:
        _logger.warning("WhatsApp interactive list aborted: missing token or sender phone_number_id")
        return False

    clean_digits = re.sub(r'\D', '', to_phone or '')
    formatted_phone = f"91{clean_digits[-10:]}" if len(clean_digits) >= 10 else clean_digits

    built_sections = []
    remaining_budget = 10
    if sections:
        for sec in sections:
            if remaining_budget <= 0:
                break
            sec_rows = []
            for r in (sec.get("rows") or [])[:remaining_budget]:
                entry = {
                    "id": str(r["id"])[:200],
                    "title": str(r["title"])[:24],
                }
                if r.get("description"):
                    entry["description"] = str(r["description"])[:72]
                sec_rows.append(entry)
                remaining_budget -= 1
            if sec_rows:
                built_sections.append({
                    "title": str(sec.get("title") or "Available Slots")[:24],
                    "rows": sec_rows,
                })
    else:
        safe_rows = []
        for r in (rows or [])[:10]:
            entry = {
                "id": str(r["id"])[:200],
                "title": str(r["title"])[:24],
            }
            if r.get("description"):
                entry["description"] = str(r["description"])[:72]
            safe_rows.append(entry)
        if safe_rows:
            built_sections.append({
                "title": (section_title or "Available Slots")[:24],
                "rows": safe_rows,
            })

    if not built_sections:
        return False

    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": formatted_phone,
        "type": "interactive",
        "interactive": {
            "type": "list",
            "body": {"text": body_text[:1024]},
            "action": {
                "button": (button_label or "Select Slot")[:20],
                "sections": built_sections,
            },
        },
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    try:
        res = requests.post(f"{api_url}/{phone_number_id}/messages", json=payload, headers=headers, timeout=10)
        resp_json = res.json() if res.content else {}
        ok = res.status_code in (200, 201) and bool(resp_json.get('messages'))
        wamid = resp_json.get('messages', [{}])[0].get('id') if ok else False
        err = '' if ok else resp_json.get('error', {}).get('message', res.text[:300])
        env['whatsapp.message.queue'].sudo().create({
            'meta_template_name': 'session_interactive_list',
            'phone_number_id': phone_number_id,
            'clinic_id': clinic.id if clinic else False,
            'patient_name': patient.name if patient else formatted_phone,
            'phone': formatted_phone,
            'message_body': body_text,
            'wamid': wamid,
            'response_json': res.text,
            'error_message': err or False,
            'res_model': 'clinic.patient' if patient else False,
            'res_id': patient.id if patient else False,
            'state': 'sent' if ok else 'error',
        })
        return ok
    except Exception as e:
        _logger.exception("Failed interactive list dispatch: %s", str(e))
        return False



def _send_whatsapp_interactive_buttons(env, phone_number_id, to_phone, body_text, buttons, patient=False, clinic=False):
    """Sends an interactive WhatsApp Reply Buttons message (max 3 buttons, title <= 20 chars) within the 24h window."""
    ICP = env['ir.config_parameter'].sudo()
    api_url = (ICP.get_param('clinic_whatsapp.api_url') or 'https://graph.facebook.com/v26.0').rstrip('/')
    token = (ICP.get_param('clinic_whatsapp.api_key') or '').strip()

    if not token or not phone_number_id:
        _logger.warning("WhatsApp interactive buttons aborted: missing token or sender phone_number_id")
        return False

    clean_digits = re.sub(r'\D', '', to_phone or '')
    formatted_phone = f"91{clean_digits[-10:]}" if len(clean_digits) >= 10 else clean_digits

    safe_buttons = []
    for b in (buttons or [])[:3]:
        safe_buttons.append({
            "type": "reply",
            "reply": {
                "id": str(b["id"])[:256],
                "title": str(b["title"])[:20],
            },
        })

    payload = {
        "messaging_product": "whatsapp",
        "recipient_type": "individual",
        "to": formatted_phone,
        "type": "interactive",
        "interactive": {
            "type": "button",
            "body": {"text": body_text[:1024]},
            "action": {"buttons": safe_buttons},
        },
    }
    headers = {
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
    }

    try:
        res = requests.post(f"{api_url}/{phone_number_id}/messages", json=payload, headers=headers, timeout=10)
        resp_json = res.json() if res.content else {}
        ok = res.status_code in (200, 201) and bool(resp_json.get('messages'))
        wamid = resp_json.get('messages', [{}])[0].get('id') if ok else False
        err = '' if ok else resp_json.get('error', {}).get('message', res.text[:300])
        env['whatsapp.message.queue'].sudo().create({
            'meta_template_name': 'session_interactive_buttons',
            'phone_number_id': phone_number_id,
            'clinic_id': clinic.id if clinic else False,
            'patient_name': patient.name if patient else formatted_phone,
            'phone': formatted_phone,
            'message_body': body_text,
            'wamid': wamid,
            'response_json': res.text,
            'error_message': err or False,
            'res_model': 'clinic.patient' if patient else False,
            'res_id': patient.id if patient else False,
            'state': 'sent' if ok else 'error',
        })
        return ok
    except Exception as e:
        _logger.exception("Failed interactive buttons dispatch: %s", str(e))
        return False


def _build_therapist_sections(detailed_slots, id_prefix, clinic_name, date_str, page=0, more_id=None):
    """Builds WhatsApp interactive list sections (<= 10 rows total) with 'More Slots' pagination when > 10 rows."""
    from collections import OrderedDict
    grouped = OrderedDict()
    for hr, lbl, tid, tname in detailed_slots:
        grouped.setdefault((tid, tname), []).append((hr, lbl))

    # Interleave slots across therapists so every page shows a balanced mix of morning & afternoon/evening times
    interleaved = []
    max_len = max((len(v) for v in grouped.values()), default=0)
    for i in range(max_len):
        for (tid, tname), items in grouped.items():
            if i < len(items):
                hr, lbl = items[i]
                interleaved.append((tid, tname, hr, lbl))

    total = len(interleaved)
    if total <= 10:
        page_items = interleaved
        has_more = False
    else:
        start = page * 9
        if start >= total:
            start = 0
            page = 0
        page_items = interleaved[start:start + 9]
        has_more = (start + 9) < total

    sec_map = OrderedDict()
    for tid, tname, hr, lbl in page_items:
        sec_map.setdefault((tid, tname), []).append({
            "id": f"{id_prefix}_{tid}_{hr}",
            "title": lbl,
            "description": f"{tname} • {date_str}",
        })

    sections = [{"title": (tname or "Therapist")[:24], "rows": rows} for (_tid, tname), rows in sec_map.items()]
    if has_more and more_id:
        sections.append({
            "title": "More Timings",
            "rows": [{
                "id": f"{more_id}_{page + 1}",
                "title": "More Slots (Later)",
                "description": "View afternoon & evening slots",
            }],
        })
    return sections

def _send_reschedule_slot_picker(env, dispatch_phone_id, from_phone, app, force_all_therapists=False, page=0):
    """Shows preferred sticky therapist slots first; if unavailable, prompts Choose Another or Cancel Therapy."""
    import pytz
    local_tz = pytz.timezone('Asia/Kolkata')
    cur_local = pytz.utc.localize(app.start_datetime).astimezone(local_tz)
    target_date = cur_local.date()
    clinic = app.clinic_id
    patient = app.patient_id

    Appointment = env['clinic.schedule.appointment'].sudo()
    sticky_t = Appointment._get_preferred_sticky_therapist(clinic, patient)

    if sticky_t and not force_all_therapists:
        sticky_slots = Appointment._get_therapist_specific_open_slots(
            clinic, patient, target_date, therapist_id=sticky_t.id, exclude_hour=cur_local.hour
        )
        if sticky_slots:
            sections = _build_therapist_sections(
                sticky_slots, f"resched_{app.id}", clinic.name, target_date.strftime('%d %b')
            )
            body_text = (
                f"Dear {patient.name}, your preferred therapist *{sticky_t.name}* has the following open slots "
                f"at {clinic.name} on {target_date.strftime('%d %b %Y')}. Tap 'Select New Slot' below:"
            )
            _send_whatsapp_interactive_list(
                env, dispatch_phone_id, from_phone,
                body_text=body_text, button_label="Select New Slot",
                section_title=sticky_t.name[:24], rows=[], sections=sections,
                patient=patient, clinic=clinic,
            )
            return True
        else:
            warn_text = (
                f"Your preferred therapist (*{sticky_t.name}*) is not available on {target_date.strftime('%d %b %Y')}. "
                f"You can choose another therapist or cancel the therapy."
            )
            _send_whatsapp_interactive_buttons(
                env, dispatch_phone_id, from_phone,
                body_text=warn_text,
                buttons=[
                    {"id": f"resched_other_yes_{app.id}", "title": "Choose Another"},
                    {"id": f"cancel_therapy_app_{app.id}", "title": "Cancel Therapy"},
                ],
                patient=patient, clinic=clinic,
            )
            return True

    detailed_slots = Appointment._get_therapist_specific_open_slots(
        clinic, patient, target_date, exclude_hour=cur_local.hour
    )
    if not detailed_slots:
        msg = (
            f"Dear {patient.name}, no other slots matching your therapist preference are open at {clinic.name} "
            f"on {target_date.strftime('%d %b %Y')}. Our clinic admin will contact you shortly to assist."
        )
        _send_whatsapp_session_text(env, dispatch_phone_id, from_phone, msg)
        return True

    sections = _build_therapist_sections(
        detailed_slots, f"resched_{app.id}", clinic.name, target_date.strftime('%d %b')
    )
    body_text = (
        f"Dear {patient.name}, tap 'Select New Slot' below to choose an available therapist and time "
        f"at {clinic.name} for {target_date.strftime('%d %b %Y')}:"
    )
    _send_whatsapp_interactive_list(
        env, dispatch_phone_id, from_phone,
        body_text=body_text, button_label="Select New Slot",
        section_title=target_date.strftime('%d %b %Y Slots'), rows=[], sections=sections,
        patient=patient, clinic=clinic,
    )
    return True


def _handle_patient_self_booking(env, dispatch_phone_id, from_phone, clean_phone_10, chosen_option, clinic_obj, matched_queue=False, interactive_id=''):
    """Allows patients to pick their sticky therapist or another therapist, confirm ('Sure'), and reflect in slotter."""
    import pytz
    from datetime import datetime, timedelta

    Patient = env['clinic.patient'].sudo()
    patient = False
    if matched_queue and matched_queue.res_model == 'clinic.patient' and matched_queue.res_id:
        cand = Patient.browse(matched_queue.res_id)
        if cand.exists():
            patient = cand
    if not patient:
        p_domains = [('phone', 'ilike', clean_phone_10)]
        if 'mobile' in Patient._fields:
            p_domains = ['|', ('mobile', 'ilike', clean_phone_10)] + p_domains
        if 'partner_id' in Patient._fields:
            p_domains = ['|', ('partner_id.mobile', 'ilike', clean_phone_10), '|', ('partner_id.phone', 'ilike', clean_phone_10)] + p_domains
        patient = Patient.search([('remaining_sessions', '>', 0)] + p_domains, order='id desc', limit=1)
        if not patient:
            patient = Patient.search(p_domains, order='id desc', limit=1)
    if not patient:
        return False

    enr = env['patient.enrollment'].sudo().search([
        ('patient_id', '=', patient.id),
        ('payment_state', '=', 'paid'),
        ('active', '=', True),
        ('state', '=', 'active'),
    ], limit=1)
    clinic = (enr.clinic_id if enr else False) or patient.clinic_id or clinic_obj
    if not clinic:
        return False

    local_tz = pytz.timezone('Asia/Kolkata')
    tomorrow = datetime.now(local_tz).date() + timedelta(days=1)
    Appointment = env['clinic.schedule.appointment'].sudo()
    text_clean = (chosen_option or '').strip()
    inter_id = str(interactive_id or '').strip()

    # A1. Patient chose "Cancel Therapy"
    if inter_id == 'cancel_therapy_new' or inter_id == 'other_therapist_no':
        sticky_t = Appointment._get_preferred_sticky_therapist(clinic, patient)
        if 'clinic.schedule.change.log' in env:
            env['clinic.schedule.change.log'].sudo().create({
                'clinic_id': clinic.id,
                'patient_id': patient.id,
                'target_date': tomorrow,
                'event_type': 'cancelled_unscheduled_unavailable',
                'preferred_therapist_id': sticky_t.id if sticky_t else False,
                'reason': f"Preferred therapist {sticky_t.name} unavailable" if sticky_t else "Cancelled via WhatsApp",
            })
        _send_whatsapp_session_text(
            env, dispatch_phone_id, from_phone,
            f"Understood, {patient.name}. Your therapy session for tomorrow ({tomorrow.strftime('%d %b %Y')}) has been cancelled and no slot was booked."
        )
        return True

    if inter_id.startswith('cancel_therapy_app_') or inter_id.startswith('resched_other_no_'):
        sticky_t = Appointment._get_preferred_sticky_therapist(clinic, patient)
        app_id_str = inter_id.split('_')[-1]
        if app_id_str.isdigit():
            target_app = Appointment.browse(int(app_id_str))
            if target_app.exists():
                Appointment._cancel_patient_slot_via_whatsapp(
                    target_app, reason='preferred_therapist_unavailable', preferred_therapist=sticky_t
                )
        _send_whatsapp_session_text(
            env, dispatch_phone_id, from_phone,
            f"Understood, {patient.name}. Your therapy session has been cancelled and updated on the clinic schedule."
        )
        return True

    # A2. Preferred therapist unavailable -> patient clicked "Choose Another" for Reschedule
    if inter_id.startswith('resched_other_yes_'):
        app_id_str = inter_id.split('_')[-1]
        if app_id_str.isdigit():
            target_app = Appointment.browse(int(app_id_str))
            if target_app.exists():
                return _send_reschedule_slot_picker(env, dispatch_phone_id, from_phone, target_app, force_all_therapists=True)

    # A3. Final confirmation tap: "Sure" for New Booking -> confirm_book_<tid>_<hour>
    if inter_id.startswith('confirm_book_'):
        parts = inter_id.split('_')
        chosen_tid = int(parts[2]) if len(parts) == 4 and parts[2].isdigit() else None
        hr_str = parts[-1]
        if hr_str.isdigit():
            booked = Appointment._book_patient_self_slot(clinic, patient, tomorrow, int(hr_str), therapist_id=chosen_tid)
            if booked:
                s_local = pytz.utc.localize(booked.start_datetime).astimezone(local_tz)
                e_local = pytz.utc.localize(booked.end_datetime).astimezone(local_tz)
                t_name = booked.therapist_id.name if booked.therapist_id else "your therapist"
                msg = (
                    f"Confirmed! Your therapy session at {clinic.name} with {t_name} is booked for "
                    f"{tomorrow.strftime('%d %b %Y')} from {s_local.strftime('%I:%M %p')} to {e_local.strftime('%I:%M %p')}. "
                    f"Please arrive 15 minutes early."
                )
                _send_whatsapp_session_text(env, dispatch_phone_id, from_phone, msg)
            else:
                _send_whatsapp_session_text(
                    env, dispatch_phone_id, from_phone,
                    "Sorry, that slot was just taken. Please tap 'Select Slot' to pick another available time."
                )
            return True

    # B. Final confirmation tap: "Sure" for Reschedule -> confirm_resched_<app_id>_<tid>_<hour>
    if inter_id.startswith('confirm_resched_'):
        parts = inter_id.split('_')
        if len(parts) == 5 and parts[2].isdigit() and parts[3].isdigit() and parts[4].isdigit():
            target_app = Appointment.browse(int(parts[2]))
            moved = Appointment._reschedule_patient_slot(target_app, int(parts[4]), therapist_id=int(parts[3]))
        elif len(parts) == 4 and parts[2].isdigit() and parts[3].isdigit():
            target_app = Appointment.browse(int(parts[2]))
            moved = Appointment._reschedule_patient_slot(target_app, int(parts[3]))
        else:
            moved = False
        if moved:
            s_local = pytz.utc.localize(moved.start_datetime).astimezone(local_tz)
            e_local = pytz.utc.localize(moved.end_datetime).astimezone(local_tz)
            t_name = moved.therapist_id.name if moved.therapist_id else "your therapist"
            msg = (
                f"Confirmed! Your therapy session at {moved.clinic_id.name} with {t_name} has been rescheduled to "
                f"{s_local.strftime('%d %b %Y')} from {s_local.strftime('%I:%M %p')} to {e_local.strftime('%I:%M %p')}. "
                f"Please arrive 15 minutes early."
            )
            _send_whatsapp_session_text(env, dispatch_phone_id, from_phone, msg)
        else:
            _send_whatsapp_session_text(
                env, dispatch_phone_id, from_phone,
                "Sorry, that slot was just taken. Please tap 'Select New Slot' to pick another available time."
            )
        return True

    # C0. Pagination tap: "More Slots (Later)" -> resched_more_<app_id>_<page> or slot_more_<page>
    if inter_id.startswith('resched_more_'):
        parts = inter_id.split('_')
        if len(parts) == 4 and parts[2].isdigit() and parts[3].isdigit():
            target_app = Appointment.browse(int(parts[2]))
            if target_app.exists():
                return _send_reschedule_slot_picker(
                    env, dispatch_phone_id, from_phone, target_app, force_all_therapists=True, page=int(parts[3])
                )

    # C. "Choose Another" button tap -> reopen the relevant slot picker
    if inter_id.startswith('reopen_resched_'):
        app_id_str = inter_id.split('_')[-1]
        if app_id_str.isdigit():
            target_app = Appointment.browse(int(app_id_str))
            if target_app.exists():
                return _send_reschedule_slot_picker(env, dispatch_phone_id, from_phone, target_app, force_all_therapists=True)

    # D. Step 1 Slot Selection for Reschedule: "resched_<app_id>_<tid>_<hour>" -> ask "Are you sure?"
    if inter_id.startswith('resched_'):
        parts = inter_id.split('_')
        if len(parts) in (3, 4) and all(p.isdigit() for p in parts[1:]):
            target_app = Appointment.browse(int(parts[1]))
            sel_tid = int(parts[2]) if len(parts) == 4 else None
            new_hr = int(parts[-1])
            if target_app.exists():
                cur_local = pytz.utc.localize(target_app.start_datetime).astimezone(local_tz)
                t_date = cur_local.date()
                detailed_slots = Appointment._get_therapist_specific_open_slots(
                    target_app.clinic_id, target_app.patient_id, t_date,
                    therapist_id=sel_tid, exclude_hour=cur_local.hour
                )
                match = next((s for s in detailed_slots if s[0] == new_hr), None)
                if not match:
                    _send_whatsapp_session_text(
                        env, dispatch_phone_id, from_phone,
                        "Sorry, that slot is no longer available. Please pick another slot."
                    )
                    return _send_reschedule_slot_picker(env, dispatch_phone_id, from_phone, target_app, force_all_therapists=True)

                warn_body = (
                    f"You selected *{match[1]}* with *{match[3]}* on *{t_date.strftime('%d %b %Y')}* at *{target_app.clinic_id.name}*.\n\n"
                    f"Please note: Once confirmed, you cannot change this slot later on. Are you sure?"
                )
                _send_whatsapp_interactive_buttons(
                    env, dispatch_phone_id, from_phone,
                    body_text=warn_body,
                    buttons=[
                        {"id": f"confirm_resched_{target_app.id}_{match[2]}_{new_hr}", "title": "Sure"},
                        {"id": f"reopen_resched_{target_app.id}", "title": "Choose Another"},
                    ],
                    patient=target_app.patient_id, clinic=target_app.clinic_id,
                )
                return True

    # E. Check existing tomorrow appointment for new-booking flows
    start_day_utc = local_tz.localize(datetime.combine(tomorrow, datetime.min.time())).astimezone(pytz.utc).replace(tzinfo=None)
    end_day_utc = local_tz.localize(datetime.combine(tomorrow, datetime.max.time())).astimezone(pytz.utc).replace(tzinfo=None)
    existing_app = Appointment.search([
        ('patient_id', '=', patient.id),
        ('slot_type', '=', 'patient'),
        ('start_datetime', '>=', start_day_utc),
        ('start_datetime', '<=', end_day_utc),
        ('attendance_state', 'not in', ('no_show', 'cancelled')),
    ], limit=1)

    if 'reschedule' in text_clean.lower() and existing_app:
        if existing_app.wa_response_status != 'rescheduled':
            existing_app.with_context(bypass_matrix_lock=True, bypass_notification_reset=True).write({
                'wa_response_status': 'rescheduled',
            })
        return _send_reschedule_slot_picker(env, dispatch_phone_id, from_phone, existing_app)

    if existing_app:
        if existing_app.wa_response_status != 'confirmed':
            existing_app.with_context(bypass_matrix_lock=True, bypass_notification_reset=True).write({
                'wa_response_status': 'confirmed',
                'notification_status': 'wa_delivered',
            })
        s_local = pytz.utc.localize(existing_app.start_datetime).astimezone(local_tz)
        e_local = pytz.utc.localize(existing_app.end_datetime).astimezone(local_tz)
        msg = (
            f"Dear {patient.name}, your therapy session at {existing_app.clinic_id.name or clinic.name} "
            f"is already scheduled for tomorrow ({tomorrow.strftime('%d %b %Y')}) from "
            f"{s_local.strftime('%I:%M %p')} to {e_local.strftime('%I:%M %p')}."
        )
        _send_whatsapp_session_text(env, dispatch_phone_id, from_phone, msg)
        return True

    if patient.patient_status != 'active' or (patient.remaining_sessions or 0) <= 0:
        return False

    # F. Step 1 Slot Selection for New Booking: "slot_<tid>_<hour>" -> ask "Are you sure?"
    if inter_id.startswith('slot_'):
        parts = inter_id.split('_')
        sel_tid = int(parts[1]) if len(parts) == 3 and parts[1].isdigit() else None
        hr_part = parts[-1]
        if hr_part.isdigit():
            selected_hour = int(hr_part)
            detailed_slots = Appointment._get_therapist_specific_open_slots(
                clinic, patient, tomorrow, therapist_id=sel_tid
            )
            match = next((s for s in detailed_slots if s[0] == selected_hour), None)
            if not match:
                _send_whatsapp_session_text(
                    env, dispatch_phone_id, from_phone,
                    "Sorry, that slot is no longer available. Please choose another slot."
                )
            else:
                warn_body = (
                    f"You selected *{match[1]}* with *{match[3]}* on *{tomorrow.strftime('%d %b %Y')}* at *{clinic.name}*.\n\n"
                    f"Please note: Once confirmed, you cannot change this slot later on. Are you sure?"
                )
                _send_whatsapp_interactive_buttons(
                    env, dispatch_phone_id, from_phone,
                    body_text=warn_body,
                    buttons=[
                        {"id": f"confirm_book_{match[2]}_{selected_hour}", "title": "Sure"},
                        {"id": "reopen_book_all", "title": "Choose Another"},
                    ],
                    patient=patient, clinic=clinic,
                )
                return True

    # G. Open Slot List on "Book Now", "Choose Another", or "More Slots (Later)" (slot_more_<page>)
    page = 0
    if inter_id.startswith('slot_more_') and inter_id.split('_')[-1].isdigit():
        page = int(inter_id.split('_')[-1])
    force_all = inter_id in ('other_therapist_yes', 'reopen_book_all') or inter_id.startswith('slot_more_')
    if force_all or inter_id == 'reopen_book' or 'book' in text_clean.lower():
        sticky_t = Appointment._get_preferred_sticky_therapist(clinic, patient)
        if sticky_t and not force_all:
            sticky_slots = Appointment._get_therapist_specific_open_slots(
                clinic, patient, tomorrow, therapist_id=sticky_t.id
            )
            if sticky_slots:
                sections = _build_therapist_sections(
                    sticky_slots, "slot", clinic.name, tomorrow.strftime('%d %b')
                )
                body_text = (
                    f"Dear {patient.name}, your preferred therapist *{sticky_t.name}* is available tomorrow "
                    f"({tomorrow.strftime('%d %b %Y')}) at {clinic.name}. Tap 'Select Slot' below to pick your time:"
                )
                _send_whatsapp_interactive_list(
                    env, dispatch_phone_id, from_phone,
                    body_text=body_text, button_label="Select Slot",
                    section_title=sticky_t.name[:24], rows=[], sections=sections,
                    patient=patient, clinic=clinic,
                )
                return True
            else:
                warn_text = (
                    f"Your preferred therapist (*{sticky_t.name}*) is not available for tomorrow "
                    f"({tomorrow.strftime('%d %b %Y')}). You can choose another therapist or cancel the therapy."
                )
                _send_whatsapp_interactive_buttons(
                    env, dispatch_phone_id, from_phone,
                    body_text=warn_text,
                    buttons=[
                        {"id": "other_therapist_yes", "title": "Choose Another"},
                        {"id": "cancel_therapy_new", "title": "Cancel Therapy"},
                    ],
                    patient=patient, clinic=clinic,
                )
                return True

        # Fallback: show slots grouped by eligible same-gender therapists
        detailed_slots = Appointment._get_therapist_specific_open_slots(clinic, patient, tomorrow)
        if not detailed_slots:
            msg = (
                f"Dear {patient.name}, all slots matching your therapist preference at {clinic.name} for tomorrow "
                f"({tomorrow.strftime('%d %b %Y')}) are currently full. Please call our clinic admin at {clinic.get_helpline_display()} for assistance."
            )
            _send_whatsapp_session_text(env, dispatch_phone_id, from_phone, msg)
        else:
            sections = _build_therapist_sections(
                detailed_slots, "slot", clinic.name, tomorrow.strftime('%d %b')
            )
            body_text = (
                f"Dear {patient.name}, please tap 'Select Slot' below to choose an available therapist and time "
                f"at {clinic.name} for tomorrow ({tomorrow.strftime('%d %b %Y')}):"
            )
            _send_whatsapp_interactive_list(
                env, dispatch_phone_id, from_phone,
                body_text=body_text, button_label="Select Slot",
                section_title=tomorrow.strftime('%d %b %Y Slots'), rows=[], sections=sections,
                patient=patient, clinic=clinic,
            )
        return True

    return False



class WhatsAppWebhookController(http.Controller):

    @http.route('/whatsapp/webhook', type='http', auth='public', methods=['GET'], csrf=False)
    def verify_webhook(self, **kwargs):
        mode = kwargs.get('hub.mode') or request.params.get('hub.mode')
        token = kwargs.get('hub.verify_token') or request.params.get('hub.verify_token')
        challenge = kwargs.get('hub.challenge') or request.params.get('hub.challenge')

        configured_token = (
                request.env['ir.config_parameter'].sudo().get_param('clinic_whatsapp.verify_token')
                or 'clinic_wa_verify_2026'
        ).strip()

        if mode == 'subscribe' and token == configured_token:
            return request.make_response(str(challenge), headers=[('Content-Type', 'text/plain; charset=utf-8')])

        return request.make_response("Forbidden", headers=[('Content-Type', 'text/plain; charset=utf-8')], status=403)

    @http.route('/whatsapp/webhook', type='json', auth='public', methods=['POST'], csrf=False)
    def receive_webhook(self):
        try:
            data = json.loads(request.httprequest.data.decode('utf-8'))
        except Exception:
            data = request.params or {}

        env = request.env

        for entry in data.get('entry', []):
            for change in entry.get('changes', []):
                val = change.get('value', {})
                sender_phone_id = val.get('metadata', {}).get('phone_number_id')

                # 1. Delivery & Read Receipts
                for status_obj in val.get('statuses', []):
                    wamid = status_obj.get('id')
                    status_str = status_obj.get('status')
                    if not wamid:
                        continue
                    q = env['whatsapp.message.queue'].sudo().search([('wamid', '=', wamid)], limit=1)
                    if not q:
                        continue
                    if status_str in ('delivered', 'read'):
                        q.write({'state': status_str})
                    elif status_str == 'failed':
                        errs = status_obj.get('errors') or []
                        err_txt = "; ".join(f"[{e.get('code')}] {e.get('title')}: {e.get('message', '')}" for e in errs) or 'Meta delivery failed'
                        q.write({'state': 'error', 'error_message': err_txt})

                # 2. Inbound Messages Processing
                for msg in val.get('messages', []):
                    from_phone = msg.get('from', '')
                    raw_msg_id = msg.get('id')
                    if raw_msg_id:
                        if raw_msg_id in _PROCESSED_WAMIDS or env['whatsapp.message.reply'].sudo().search_count([('wamid', '=', raw_msg_id)]):
                            continue
                        _PROCESSED_WAMIDS.add(raw_msg_id)
                        if len(_PROCESSED_WAMIDS) > 5000:
                            _PROCESSED_WAMIDS.clear()
                    context_wamid = msg.get('context', {}).get('id')
                    msg_type = msg.get('type', 'text')
                    interactive_id = ''
                    clean_phone_10 = _normalize_phone(from_phone)

                    # Classify message type accurately
                    if msg_type == 'button':
                        chosen_option = msg.get('button', {}).get('text', '').strip()
                        reply_type = 'quick_reply'
                    elif msg_type == 'interactive':
                        inter = msg.get('interactive', {})
                        btn_rep = inter.get('button_reply', {})
                        lst_rep = inter.get('list_reply', {})
                        chosen_option = (btn_rep.get('title') or lst_rep.get('title') or '').strip()
                        interactive_id = (btn_rep.get('id') or lst_rep.get('id') or '').strip()
                        if lst_rep or interactive_id.startswith(('confirm_book_', 'confirm_resched_', 'reopen_')):
                            reply_type = 'interactive'
                        else:
                            reply_type = 'quick_reply'
                    else:
                        chosen_option = msg.get('text', {}).get('body', '').strip()
                        reply_type = 'text'

                    # Match Queue Record (if button click replying to our message)
                    matched_queue = env['whatsapp.message.queue'].sudo().search(
                        [('wamid', '=', context_wamid)], limit=1
                    ) if context_wamid else False

                    # Intelligent Patient & Clinic Resolution
                    patient_name = False
                    clinic_obj = False
                    appointment_obj = False

                    if matched_queue:
                        patient_name = matched_queue.patient_name
                        clinic_obj = matched_queue.clinic_id
                        if matched_queue.res_model == 'clinic.schedule.appointment' and matched_queue.res_id:
                            appointment_obj = env['clinic.schedule.appointment'].sudo().browse(matched_queue.res_id)

                    # Fallback Resolution: Search recent appointment or contact by phone
                    if not patient_name or patient_name == 'Patient' or not clinic_obj:
                        app_dom = [('patient_id.phone', 'ilike', clean_phone_10)]
                        if 'mobile' in env['clinic.patient']._fields:
                            app_dom = ['|', ('patient_id.mobile', 'ilike', clean_phone_10)] + app_dom
                        recent_app = env['clinic.schedule.appointment'].sudo().search(app_dom, order='id desc', limit=1)

                        if recent_app:
                            appointment_obj = recent_app
                            patient_name = recent_app.patient_id.name
                            clinic_obj = recent_app.clinic_id
                        else:
                            partner = env['res.partner'].sudo().search([
                                '|', ('mobile', 'ilike', clean_phone_10),
                                ('phone', 'ilike', clean_phone_10)
                            ], limit=1)
                            if partner:
                                patient_name = partner.name

                    patient_name = patient_name or 'Patient'
                    dispatch_phone_id = sender_phone_id or (
                        matched_queue.phone_number_id if matched_queue else '1395062320356609')
                    helpline_str = clinic_obj.get_helpline_display() if clinic_obj else '9082777624'
                    clinic_title = clinic_obj.name if clinic_obj else 'ResearchAyu Knee Clinics'

                    # -------------------------------------------------------------
                    # 1. ANTI-FLIP-FLOP GUARD: Check for Prior Button Selection
                    # -------------------------------------------------------------
                    if reply_type == 'quick_reply' and context_wamid:
                        prior_choice = env['whatsapp.message.reply'].sudo().search([
                            ('context_wamid', '=', context_wamid),
                            ('reply_type', '=', 'quick_reply')
                        ], order='id asc', limit=1)

                        if prior_choice:
                            locked_answer = prior_choice.selected_option
                            _logger.info(
                                "Flip-flop blocked for %s. Previous: '%s', Attempted: '%s'",
                                from_phone, locked_answer, chosen_option
                            )

                            if appointment_obj and appointment_obj.exists():
                                appointment_obj.message_post(body=(
                                    f"<b><i class='fa fa-ban text-warning'></i> WhatsApp Selection Blocked:</b> "
                                    f"Patient attempted to select <code>{chosen_option}</code>, but initial choice "
                                    f"<code>{locked_answer}</code> is locked."
                                ))

                            # Locked warning without any helpline number
                            lock_msg = (
                                f"Dear {patient_name}, you have already selected \"{locked_answer}\" for this session. "
                                f"Our clinic team will reach out to you directly if any further assistance is required."
                            )
                            _send_whatsapp_session_text(env, dispatch_phone_id, from_phone, lock_msg)
                            continue

                    # -------------------------------------------------------------
                    # 2. Record Inbound Message
                    # -------------------------------------------------------------
                    env['whatsapp.message.reply'].sudo().create({
                        'patient_name': patient_name,
                        'phone': from_phone,
                        'wamid': raw_msg_id,
                        'context_wamid': context_wamid,
                        'reply_type': reply_type,
                        'selected_option': chosen_option,
                        'message_body': chosen_option,
                        'queue_id': matched_queue.id if matched_queue else False,
                        'clinic_id': clinic_obj.id if clinic_obj else False,
                        'res_model': 'clinic.schedule.appointment' if appointment_obj else (
                            matched_queue.res_model if matched_queue else False),
                        'res_id': appointment_obj.id if appointment_obj else (
                            matched_queue.res_id if matched_queue else False),
                    })
                    env.cr.commit()

                    # -------------------------------------------------------------
                    # Action Logic & Automated Session Replies
                    # -------------------------------------------------------------
                    lower_choice = chosen_option.lower()

                    if reply_type == 'quick_reply' and 'confirm' in lower_choice:
                        if appointment_obj and appointment_obj.exists():
                            # If previously rescheduled, preserve the resolution metric
                            new_status = 'rescheduled_done' if appointment_obj.wa_response_status == 'rescheduled_done' else 'confirmed'
                            appointment_obj.with_context(bypass_matrix_lock=True, bypass_notification_reset=True).write(
                                {
                                    'notification_status': 'wa_delivered',
                                    'wa_response_status': new_status,
                                })
                            appointment_obj.message_post(body=(
                                f"<b><i class='fa fa-check-circle text-success'></i> Confirmed via WhatsApp</b> by {patient_name}."
                            ))

                        confirm_reply = (
                            f"Thank you for confirming, {patient_name}! "
                            f"Please arrive at {clinic_title} 15 minutes prior to your scheduled slot."
                        )
                        _send_whatsapp_session_text(env, dispatch_phone_id, from_phone, confirm_reply)

                    elif reply_type == 'quick_reply' and 'reschedule' in lower_choice:
                        try:
                            if not appointment_obj and clean_phone_10:
                                import pytz
                                from datetime import datetime, timedelta
                                _tz = pytz.timezone('Asia/Kolkata')
                                _today = datetime.now(_tz).date()
                                _s_utc = _tz.localize(datetime.combine(_today, datetime.min.time())).astimezone(pytz.utc).replace(tzinfo=None)
                                _e_utc = _tz.localize(datetime.combine(_today + timedelta(days=2), datetime.max.time())).astimezone(pytz.utc).replace(tzinfo=None)
                                Patient = env['clinic.patient'].sudo()
                                _p_dom = [('phone', 'ilike', clean_phone_10)]
                                if 'mobile' in Patient._fields:
                                    _p_dom = ['|', ('mobile', 'ilike', clean_phone_10)] + _p_dom
                                if 'partner_id' in Patient._fields:
                                    _p_dom = ['|', ('partner_id.mobile', 'ilike', clean_phone_10), '|', ('partner_id.phone', 'ilike', clean_phone_10)] + _p_dom
                                _pats = Patient.search(_p_dom)
                                if _pats:
                                    appointment_obj = env['clinic.schedule.appointment'].sudo().search([
                                        ('patient_id', 'in', _pats.ids),
                                        ('slot_type', '=', 'patient'),
                                        ('start_datetime', '>=', _s_utc),
                                        ('start_datetime', '<=', _e_utc),
                                        ('attendance_state', 'not in', ('completed', 'no_show')),
                                    ], order='start_datetime asc', limit=1)

                            if appointment_obj and appointment_obj.exists():
                                appointment_obj.with_context(bypass_matrix_lock=True, bypass_notification_reset=True).write({
                                    'notification_status': 'reschedule_requested',
                                    'wa_response_status': 'reschedule_requested',
                                    'reschedule_requested_at': fields.Datetime.now(),
                                })
                                appointment_obj.message_post(body=(
                                    f"<b><i class='fa fa-calendar-times-o text-danger'></i> Reschedule Requested via WhatsApp</b> by {patient_name}. "
                                    f"Existing slot remains held until reassigned."
                                ))
                                _send_reschedule_slot_picker(env, dispatch_phone_id, from_phone, appointment_obj)
                            else:
                                nl = chr(10)
                                reschedule_reply = (
                                    f"Dear {patient_name}, we have received your request to reschedule your appointment at {clinic_title}.{nl}{nl}"
                                    f"Someone from the clinic will contact you shortly to coordinate a convenient time. "
                                    f"Please note that until a new slot is confirmed, your current appointment slot remains confirmed and reserved for you."
                                )
                                _send_whatsapp_session_text(env, dispatch_phone_id, from_phone, reschedule_reply)
                            env.cr.commit()
                        except Exception as resched_err:
                            env.cr.rollback()
                            _logger.exception("Reschedule quick_reply failed for %s: %s", from_phone, str(resched_err))
                            env['whatsapp.message.queue'].sudo().create({
                                'meta_template_name': 'reschedule_picker_error',
                                'phone_number_id': dispatch_phone_id,
                                'patient_name': patient_name,
                                'phone': from_phone,
                                'message_body': f"Reschedule tap for appt {appointment_obj.id if appointment_obj else None}",
                                'error_message': str(resched_err),
                                'state': 'error',
                            })
                            env.cr.commit()
                    elif reply_type == 'quick_reply' and 'book' in lower_choice and clean_phone_10:
                        env.cr.commit()
                        try:
                            _handle_patient_self_booking(
                                env, dispatch_phone_id, from_phone, clean_phone_10, chosen_option, clinic_obj,
                                matched_queue=matched_queue, interactive_id=interactive_id
                            )
                            env.cr.commit()
                        except Exception as book_err:
                            env.cr.rollback()
                            _logger.exception("Quick-reply Book failed for %s: %s", from_phone, str(book_err))

                    elif reply_type == 'interactive' and clean_phone_10:
                        env.cr.commit()
                        try:
                            _handle_patient_self_booking(
                                env, dispatch_phone_id, from_phone, clean_phone_10, chosen_option, clinic_obj,
                                matched_queue=matched_queue, interactive_id=interactive_id
                            )
                            env.cr.commit()
                        except Exception as book_err:
                            env.cr.rollback()
                            _logger.exception("Self-booking webhook failed for %s: %s", from_phone, str(book_err))
                            env['whatsapp.message.queue'].sudo().create({
                                'meta_template_name': 'self_booking_error',
                                'phone_number_id': dispatch_phone_id,
                                'patient_name': patient_name,
                                'phone': from_phone,
                                'message_body': f"Input: {chosen_option} | Interactive ID: {interactive_id}",
                                'error_message': str(book_err),
                                'state': 'error',
                            })
                            env.cr.commit()

        return {'status': 'success'}
