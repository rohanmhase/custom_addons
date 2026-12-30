# -*- coding: utf-8 -*-
import logging

from odoo import api, fields, models
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)


class RentReminderMixin(models.AbstractModel):
    """Shared expiration-reminder engine for rent agreements and licences.

    Reminder mails fire for each configured threshold (days before end date).
    If several thresholds are due at once (server downtime, record created
    late) a single catch-up mail is sent and all due thresholds are marked,
    so the inbox is never spammed.

    All defaults (reminder days, recipient mode, global mail persons) are
    fetched from the single rent.config record — there is no settings screen.
    """

    _name = "rent.reminder.mixin"
    _description = "Expiry Reminder Mixin"

    # ---- reminder configuration -------------------------------------
    reminder_thresholds = fields.Char(
        string="Reminder Days Before",
        default=lambda self: self._default_reminder_thresholds(),
        help="Comma-separated days before the end date, e.g. 30,15,7,1.\n"
        "One mail is sent at each threshold.",
    )
    recipient_mode = fields.Selection(
        selection=[
            ("global", "Global list only"),
            ("specific", "Specific people"),
            ("both", "Global list + specific people"),
        ],
        string="Mail Recipients",
        default=lambda self: self._default_recipient_mode(),
        required=True,
        help="Global list is configured in Configuration > Reminder Configuration.",
    )
    recipient_ids = fields.Many2many(
        "res.partner",
        string="Specific Recipients",
        help="People to notify when mode includes 'Specific people'.",
    )

    # ---- sent log ----------------------------------------------------
    reminded_thresholds = fields.Char(
        string="Thresholds Already Reminded",
        readonly=True,
        copy=False,
        help="Internal log of thresholds already mailed for the current end date.",
    )
    last_reminder_at = fields.Datetime(
        string="Last Reminder Sent",
        readonly=True,
        copy=False,
    )

    # derived convenience for views / mail templates
    expiry_days_left = fields.Integer(
        string="Days to Expiry", compute="_compute_expiry_days_left"
    )

    @api.depends("date_end", "state")
    def _compute_expiry_days_left(self):
        today = fields.Date.context_today(self)
        eligible = self._reminder_state_value()
        for rec in self:
            date_end = rec._get_expiry_date()
            if date_end and rec.state == eligible:
                rec.expiry_days_left = (date_end - today).days
            else:
                rec.expiry_days_left = 0

    # -----------------------------------------------------------------
    # defaults — fetched only from the rent.config configuration record
    # -----------------------------------------------------------------
    @api.model
    def _default_reminder_thresholds(self):
        return self.env["rent.config"]._get_config().default_reminder_thresholds or "30,15,7,1"

    @api.model
    def _default_recipient_mode(self):
        return self.env["rent.config"]._get_config().default_recipient_mode or "global"

    # -----------------------------------------------------------------
    # validation / parsing helpers
    # -----------------------------------------------------------------
    @api.constrains("reminder_thresholds")
    def _check_reminder_thresholds(self):
        for rec in self:
            rec._parse_thresholds(rec.reminder_thresholds)

    @api.model
    def _parse_thresholds(self, value):
        """Return a sorted-desc list of positive ints.

        Raises ValidationError on bad input.
        """
        if not value:
            return []
        result = set()
        for token in str(value).replace(";", ",").split(","):
            token = token.strip()
            if not token:
                continue
            try:
                days = int(token)
            except ValueError:
                raise ValidationError(
                    "Reminder days must be comma-separated whole numbers, e.g. 30,15,7,1. "
                    "Got: '%s'" % token
                )
            if days < 0:
                raise ValidationError("Reminder days cannot be negative.")
            result.add(days)
        return sorted(result, reverse=True)

    # -----------------------------------------------------------------
    # recipient resolution
    # -----------------------------------------------------------------
    def _get_reminder_recipients(self):
        """Return mail addresses (list of strings) according to recipient_mode."""
        self.ensure_one()
        recipients = self.env["res.partner"]
        if self.recipient_mode in ("global", "both"):
            recipients |= self._get_global_recipients()
        if self.recipient_mode in ("specific", "both"):
            recipients |= self.recipient_ids
        emails = []
        for partner in recipients:
            email = (partner.email or "").strip()
            if email and email not in emails:
                emails.append(email)
        return emails

    @api.model
    def _get_global_recipients(self):
        return self.env["rent.config"]._get_config().default_recipient_ids

    # -----------------------------------------------------------------
    # hooks implemented by concrete models
    # -----------------------------------------------------------------
    def _get_expiry_date(self):
        """Date the reminder counts down to."""
        raise NotImplementedError

    @api.model
    def _reminder_state_value(self):
        """State value that makes records eligible for reminders."""
        raise NotImplementedError

    def _get_reminder_template(self):
        """mail.template record used when sending."""
        raise NotImplementedError

    def _get_reminder_subject_label(self):
        """Short human label used in logs, e.g. 'Rent agreement'."""
        raise NotImplementedError

    def _mark_expired(self):
        """Move records whose end date has passed to Expired."""
        raise NotImplementedError

    def _reset_reminder_log(self):
        self.write({"reminded_thresholds": False, "last_reminder_at": False})

    def write(self, vals):
        res = super().write(vals)
        if "date_end" in vals and not self.env.context.get("ra_skip_log_reset"):
            self._reset_reminder_log()
        return res

    # -----------------------------------------------------------------
    # cron entry point
    # -----------------------------------------------------------------
    @api.model
    def _cron_process_expiry_reminders(self):
        today = fields.Date.context_today(self)
        state = self._reminder_state_value()
        records = self.search([("state", "=", state)])
        for rec in records:
            try:
                rec._process_expiry_reminder(today)
            except Exception:
                _logger.exception(
                    "Reminder failed for %s(%s)", rec._name, rec.id)
        expired = self.search(
            [("state", "=", state), ("date_end", "<", today)]
        )
        if expired:
            expired._mark_expired()
        return True

    def _process_expiry_reminder(self, today):
        self.ensure_one()
        date_end = self._get_expiry_date()
        if not date_end:
            return
        days_left = (date_end - today).days
        if days_left < 0:
            # already past the end date; the cron will flip it to Expired instead
            return
        thresholds = self._parse_thresholds(self.reminder_thresholds or "")
        already = set(self._parse_thresholds(self.reminded_thresholds or ""))
        due = [t for t in thresholds if t not in already and days_left <= t]
        if not due:
            return
        emails = self._get_reminder_recipients()
        if not emails:
            # No one to notify -> keep thresholds pending, retry next run.
            _logger.info(
                "%s %s: reminder due (days left %s) but no recipient e-mail configured.",
                self._get_reminder_subject_label(), self.display_name, days_left,
            )
            return
        template = self._get_reminder_template()
        subject, body = self._render_reminder_content(template, days_left)
        self._send_reminder_mail(subject, body, emails)
        self._post_reminder_chatter(subject, emails, due, days_left)
        new_log = sorted(already.union(due), reverse=True)
        self.sudo().with_context(ra_skip_log_reset=True).write(
            {
                "reminded_thresholds": ",".join(str(t) for t in new_log),
                "last_reminder_at": fields.Datetime.now(),
            }
        )

    # -----------------------------------------------------------------
    # mail helpers (own composer -> robust per-record recipients)
    # -----------------------------------------------------------------
    def _send_reminder_mail(self, subject, body, emails):
        self.ensure_one()
        self.env["mail.mail"].sudo().create(
            {
                "subject": subject,
                "body_html": body,
                "email_to": ",".join(emails),
                # keep the sent mail for audit (Technical > Email > Emails)
                "auto_delete": False,
                "model": self._name,
                "res_id": self.id,
            }
        ).send()

    def _post_reminder_chatter(self, subject, emails, due, days_left):
        self.ensure_one()
        self.message_post(
            subject=subject,
            body=(
                "<p><b>Reminder sent</b> to: %s<br/>"
                "Days left: %s · Thresholds marked: %s</p>"
                % (
                    ", ".join(emails),
                    days_left,
                    ", ".join(str(t) for t in sorted(due)),
                )
            ),
            message_type="comment",
            subtype_xmlid="mail.mt_note",
        )

    def _render_reminder_content(self, template, days_left):
        """Render subject (inline template) + body_html (qweb) via mail.template.

        days_left is passed through context so the templates can print it.
        """
        self.ensure_one()
        if not template:
            label = self._get_reminder_subject_label()
            return (
                "%s expiry reminder — %s" % (label, self.display_name),
                "<p>%s %s expires on %s (%s day(s) left).</p>"
                % (label, self.display_name, self._get_expiry_date(), max(days_left, 0)),
            )
        tpl = template.with_context(ra_days_left=max(days_left, 0))
        rendered = tpl._generate_template([self.id], ["subject", "body_html"])
        values = rendered.get(self.id, {})
        subject = values.get("subject") or "%s expiry reminder" % self._get_reminder_subject_label()
        body = values.get("body_html") or ""
        return subject, body