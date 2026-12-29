# -*- coding: utf-8 -*-
from markupsafe import Markup

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError


class RentMonthlySheet(models.Model):
    """Per-agreement, per-month payment sheet (working view of the Payments tab).

    One record per agreement per calendar month. Its rows ARE the payment-log
    rows (rent.payment) of that month — the sheet, the Mark-as-Paid import and
    the payment log always show the same data. Amounts are computed from the
    owner-line rates; From/To, Arrear, both Deductions and Remarks stay
    editable until the month is confirmed or frozen. A month freezes when its
    OWN rows are marked as paid (the Mark-as-Paid import), except months
    flagged 'Hold'.
    """

    _name = "rent.monthly.sheet"
    _description = "Monthly Payment Sheet (per Agreement)"
    _inherit = ["mail.thread"]
    _order = "date_from desc, id desc"

    name = fields.Char(compute="_compute_name", store=True)
    agreement_id = fields.Many2one(
        "rent.agreement", string="Agreement", required=True,
        ondelete="cascade", index=True)
    date_from = fields.Date("From", required=True)
    date_to = fields.Date("To", required=True)
    state = fields.Selection(
        [("draft", "Draft"), ("confirmed", "Confirmed")],
        default="draft", readonly=True, copy=False)
    on_hold = fields.Boolean(
        string="On Hold", copy=False,
        help="If set, the Mark-as-Paid import will NOT lock this month, so it "
             "stays editable while other agreements of the same month are paid.")
    note = fields.Char(string="Remarks")
    is_frozen = fields.Boolean(compute="_compute_is_frozen")

    _sql_constraints = [
        ("agreement_month_uniq", "unique(agreement_id, date_from)",
         "A payment sheet for this month already exists for this agreement."),
    ]

    @api.depends("agreement_id", "date_from", "date_to")
    def _compute_name(self):
        for rec in self:
            label = rec.date_from.strftime("%B %Y") if rec.date_from else "?"
            rec.name = "%s — %s" % (label, rec.agreement_id.name or "")

    @api.constrains("date_from", "date_to")
    def _check_same_month(self):
        for w in self:
            if not (w.date_from and w.date_to):
                continue
            if (w.date_from.year, w.date_from.month) != (w.date_to.year, w.date_to.month):
                raise ValidationError(_("From and To must be inside the SAME calendar month."))
            if w.date_to < w.date_from:
                raise ValidationError(_("To date must be after From date."))

    @api.depends("state", "agreement_id", "date_from", "date_to",
                 "agreement_id.payment_ids.locked",
                 "agreement_id.payment_ids.month_from")
    def _compute_is_frozen(self):
        Payment = self.env["rent.payment"]
        for rec in self:
            if not rec.agreement_id or not rec.date_from:
                rec.is_frozen = False
                continue
            own = Payment.search_count([
                ("agreement_id", "=", rec.agreement_id.id),
                ("month_from", ">=", rec.date_from),
                ("month_to", "<=", rec.date_to),
                ("locked", "=", True),
            ])
            rec.is_frozen = bool(own)

    # ---- row fill -----------------------------------------------------
    def _ensure_lines(self):
        """One payment row per owner line active in the month (adopt existing)."""
        Payment = self.env["rent.payment"].sudo().with_context(rent_approval_skip=True)
        for sheet in self:
            ag = sheet.agreement_id
            if not ag.approved_at:
                raise UserError(_(
                    "Approve the agreement %s first — nothing can be paid before "
                    "the Administrator approves it.") % (ag.name or ""))
            if ag.state not in ("running", "expired", "terminated"):
                raise UserError(_(
                    "Rent months can only be opened for Running, Expired or "
                    "Terminated (final dues) agreements."))
            if (ag.date_start and sheet.date_to and sheet.date_to < ag.date_start) or \
                    (ag.date_end and sheet.date_from and sheet.date_from > ag.date_end):
                raise UserError(_("This month is outside the agreement dates."))
            for ol in ag.owner_ids.filtered(
                    lambda o: o._active_in_window(sheet.date_from, sheet.date_to)):
                df, dt = sheet._clip_month(ag, ol, sheet.date_from, sheet.date_to)
                if not df:
                    continue
                row = Payment.search([
                    ("agreement_id", "=", ag.id),
                    ("owner_id", "=", ol.id),
                    ("month_from", "<=", dt),
                    ("month_to", ">=", df),
                ], limit=1)
                if row:
                    if row.monthly_sheet_id != sheet:
                        row.monthly_sheet_id = sheet
                    sheet._refresh_row(row, ol, df, dt)
                    continue
                vals = ol._sheet_values(df, dt)
                vals.update({
                    "monthly_sheet_id": sheet.id,
                    "agreement_id": ag.id,
                    "owner_id": ol.id,
                    "month_from": df,
                    "month_to": dt,
                    "arrear": ol._sheet_arrear_upto(df),
                })
                Payment.create(vals)
        return True

    def _refresh_row(self, row, owner_line, df, dt):
        """Re-prorate an existing row when the owner window or the rates
        changed. Only for untouched rows of a draft, unfrozen month."""
        self.ensure_one()
        if self.state != "draft" or self.is_frozen or row.locked or row.amount_paid:
            return False
        fresh = owner_line._sheet_values(df, dt)
        fresh["month_from"] = df
        fresh["month_to"] = dt
        fresh["arrear"] = owner_line._sheet_arrear_upto(df)
        stale = (
                row.month_from != df or row.month_to != dt
                or any(abs((row[k] or 0.0) - (fresh[k] or 0.0)) > 0.001
                       for k in ("rent", "rent_gst", "maintenance", "maintenance_gst",
                                 "rent_tds", "maintenance_tds", "arrear"))
        )
        if not stale:
            return False
        row.with_context(rent_approval_skip=True).write(fresh)
        return True

    def _clip_month(self, ag, ol, m_from, m_to):
        """Clip the month window to the owner-line and agreement dates.
        Blank owner dates mean 'whole term' -> no clipping."""
        df, dt = m_from, m_to
        if ag.date_start and df < ag.date_start:
            df = ag.date_start
        if ag.date_end and dt > ag.date_end:
            dt = ag.date_end
        if ol.date_from and df < ol.date_from:
            df = ol.date_from
        if ol.date_to and dt > ol.date_to:
            dt = ol.date_to
        return (df, dt) if df <= dt else (False, False)

    # ---- actions ------------------------------------------------------
    def _log_agreement(self, message):
        """Mirror the month action into the agreement chatter."""
        for rec in self:
            if rec.agreement_id:
                rec.agreement_id.message_post(
                    body=Markup(message) % {"month": rec.name, "user": self.env.user.name},
                    subtype_xmlid="mail.mt_note")
        return True

    def action_confirm(self):
        for rec in self:
            if rec.on_hold:
                raise UserError(_(
                    "This month is ON HOLD — release the hold before confirming it."))
            if rec.is_frozen:
                raise UserError(_("This month is frozen (already marked as paid)."))
            if rec.state != "draft":
                raise UserError(_("Only draft months can be confirmed."))
            rec.state = "confirmed"
            rec.message_post(body="Month CONFIRMED by <b>%s</b>" % self.env.user.name)
        self._log_agreement("Payment month <b>%(month)s</b> CONFIRMED by <b>%(user)s</b>.")
        return True

    def action_hold(self):
        for rec in self:
            if rec.is_frozen:
                raise UserError(_("This month is already frozen (marked as paid)."))
            rec.on_hold = True
            rec.message_post(
                body="Month put ON HOLD by <b>%s</b> — the Mark-as-Paid import "
                     "will not lock it." % self.env.user.name)
        self._log_agreement("Payment month <b>%(month)s</b> put ON HOLD by <b>%(user)s</b>.")
        return True

    def action_unlock(self):
        for rec in self:
            if rec.state != "confirmed":
                raise UserError(_("Only a confirmed month can be unlocked."))
            # every row that OVERLAPS the month, not only the ones starting on
            # the 1st — an owner who starts on the 16th must be unlocked too
            rows = self.env["rent.payment"].search([
                ("agreement_id", "=", rec.agreement_id.id),
                ("month_from", "<=", rec.date_to),
                ("month_to", ">=", rec.date_from),
            ])
            if rows.filtered(lambda r: r.amount_paid):
                raise UserError(_(
                    "Cannot unlock: payments are already recorded for this month."))
            rows.with_context(rent_approval_skip=True).write({"locked": False})
            rec.write({"state": "draft"})
            rec.message_post(
                body="Month UNLOCKED by <b>%s</b> — back to draft, it can be "
                     "confirmed again." % self.env.user.name)
        self._log_agreement(
            "Payment month <b>%(month)s</b> UNLOCKED by <b>%(user)s</b> — back to draft.")
        return True

    def action_release_hold(self):
        for rec in self:
            rec.on_hold = False
            rec.message_post(body="Hold released by <b>%s</b>." % self.env.user.name)
        self._log_agreement("Hold released on payment month <b>%(month)s</b> by <b>%(user)s</b>.")
        return True

    def unlink(self):
        for rec in self:
            if rec.is_frozen:
                raise UserError(_("Frozen months cannot be deleted."))
        return super().unlink()