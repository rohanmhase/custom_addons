# -*- coding: utf-8 -*-
import calendar
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class RentOwnerLine(models.Model):
    _name = "rent.owner.line"
    _description = "Rent Agreement Owner"
    _rec_name = "owner_id"

    agreement_id = fields.Many2one(
        "rent.agreement", required=True, ondelete="cascade", index=True
    )
    company_id = fields.Many2one(related="agreement_id.company_id", store=True)
    currency_id = fields.Many2one(related="agreement_id.currency_id")
    sequence = fields.Integer(default=10)

    # owners live in the custom rent.owner table (never res.partner)
    owner_id = fields.Many2one("rent.owner", string="Owner",
                               ondelete="restrict", tracking=True)
    pan = fields.Char(related="owner_id.pan", string="PAN", store=True,
                      readonly=True)

    split_type = fields.Selection(
        selection=[("fixed", "Fixed Amount"), ("percent", "% of Period Total")],
        string="Split Type", default="fixed", required=True,
    )
    fixed_amount = fields.Monetary(string="Fixed Monthly Amount", currency_field="currency_id")
    percent = fields.Float(string="Share (%)", digits=(5, 2))

    # item 2: maintenance column like rent
    maintenance_amount = fields.Monetary(
        string="Maintenance Amount", currency_field="currency_id",
        help="Monthly maintenance amount for this owner at this location.")

    # item 1: optional rate fields — only used when filled in
    rent_gst_pct = fields.Float("Rent GST %", digits=(5, 2), tracking=True,
                                help="Optional. Applied on the rent amount.")
    rent_tds_pct = fields.Float("Rent TDS %", digits=(5, 2), tracking=True,
                                help="Optional. Applied on the rent amount.")
    maintenance_tds_pct = fields.Float("Maintenance TDS %", digits=(5, 2),
                                       tracking=True,
                                       help="Optional. Applied on the maintenance amount.")
    maintenance_gst_pct = fields.Float("Maintenance GST %", digits=(5, 2),
                                       tracking=True,
                                       help="Optional. Applied on the maintenance amount.")

    # ownership window (property sold mid-agreement: cut the old owner's
    # window, add the new owner with a later From; history stays linked)
    date_from = fields.Date(
        string="Owner From",
        help="First day this owner receives the rent. Empty = from the start.")
    date_to = fields.Date(
        string="Owner To",
        help="Last day this owner receives the rent. Empty = until the end.")

    # what this owner currently pays per month (from the period covering today)
    current_period_rent = fields.Monetary(
        string="Period Total", compute="_compute_current", currency_field="currency_id"
    )
    monthly_amount = fields.Monetary(
        string="Current Monthly Amount", compute="_compute_current", currency_field="currency_id"
    )

    @api.depends(
        "split_type", "fixed_amount", "percent",
        "agreement_id.period_ids.monthly_rent",
        "agreement_id.period_ids.date_from", "agreement_id.period_ids.date_to",
    )
    def _compute_current(self):
        today = fields.Date.context_today(self)
        for line in self:
            period = line.agreement_id.period_ids.filtered(
                lambda p: p.date_from and p.date_to and p.date_from <= today <= p.date_to
            )[:1]
            total = period.monthly_rent if period else 0.0
            line.current_period_rent = total
            line.monthly_amount = line.compute_amount(total)

    def compute_amount(self, period_total):
        """Amount this owner owes for a given period total."""
        self.ensure_one()
        if self.split_type == "percent":
            return period_total * (self.percent or 0.0) / 100.0
        return self.fixed_amount or 0.0

    # ---- guardrails ------------------------------------------------------
    @api.constrains("maintenance_amount", "rent_gst_pct", "rent_tds_pct",
                    "maintenance_gst_pct", "maintenance_tds_pct")
    def _check_line_rates(self):
        rate_fields = ("rent_gst_pct", "rent_tds_pct",
                       "maintenance_gst_pct", "maintenance_tds_pct")
        for line in self:
            if line.maintenance_amount and line.maintenance_amount < 0:
                raise ValidationError("Maintenance Amount cannot be negative.")
            for fname in rate_fields:
                val = line[fname]
                if not 0 <= val <= 100:
                    raise ValidationError("%s must be between 0 and 100 (got %s)."
                                          % (line._fields[fname].string or fname, val))

    @api.constrains("owner_id")
    def _check_owner_set(self):
        for line in self:
            if not line.owner_id:
                raise ValidationError("Owner is required on every owner line.")

    @api.constrains("split_type", "percent", "fixed_amount", "date_from", "date_to", "owner_id")
    def _check_share_total(self):
        """Rule 4: on any single DAY the owners can never claim more than the
        period rent.

        Ownership windows are respected: the owner who left on the 15th and
        the owner who starts on the 16th are NOT added together — only the
        owners who are owners on the SAME day are. A blank From/To means
        "whole agreement", so that owner is compared against everybody.
        Days outside the agreement's own start/end are ignored.
        """
        for line in self:
            ag = line.agreement_id
            if not ag or not ag.period_ids or not ag.owner_ids:
                continue
            for period in ag.period_ids:
                if not period.date_from or not period.date_to:
                    continue
                active = ag.owner_ids.filtered(
                    lambda l: l._active_in_window(period.date_from, period.date_to))
                if not active:
                    continue
                total_rent = period.monthly_rent or 0.0
                low = max(period.date_from, ag.date_start) if ag.date_start else period.date_from
                high = min(period.date_to, ag.date_end) if ag.date_end else period.date_to
                if low > high:
                    continue
                # the day-by-day picture only changes on these days
                days = {low, high}
                for o in active:
                    if o.date_from:
                        days.add(o.date_from)
                    if o.date_to:
                        days.add(o.date_to + timedelta(days=1))
                for day in sorted(d for d in days if low <= d <= high):
                    on_day = active.filtered(
                        lambda o: (not o.date_from or o.date_from <= day)
                                  and (not o.date_to or o.date_to >= day))
                    pct = sum(o.percent or 0.0 for o in on_day
                              if o.split_type == "percent")
                    if pct > 100.01:
                        raise ValidationError(
                            "Owner shares add up to %.2f %% on %s (%s → %s). "
                            "On the same day they can never be more than 100 %%."
                            % (pct, day.strftime("%m-%d-%Y"),
                               period.date_from, period.date_to))
                    amount = sum(o.compute_amount(total_rent) for o in on_day)
                    if amount > total_rent + 0.01:
                        raise ValidationError(
                            "Owner amounts add up to %.2f on %s (%s → %s), but that "
                            "period's rent is only %.2f."
                            % (amount, day.strftime("%m-%d-%Y"),
                               period.date_from, period.date_to, total_rent))

    @api.constrains("split_type", "fixed_amount", "percent")
    def _check_values(self):
        for line in self:
            if line.split_type == "percent" and (line.percent < 0 or line.percent > 100):
                raise ValidationError("Owner share %% must be between 0 and 100 (got %s)." % line.percent)
            if line.split_type == "fixed" and (line.fixed_amount or 0) < 0:
                raise ValidationError("Fixed monthly amount cannot be negative.")

    @api.constrains("date_from", "date_to")
    def _check_owner_window(self):
        for line in self:
            if line.date_from and line.date_to and line.date_to < line.date_from:
                raise ValidationError("Owner To cannot be before Owner From.")
            if not line.owner_id or not line.agreement_id:
                continue
            overlapping = line.agreement_id.owner_ids.filtered(
                lambda o: o.id != line.id and o.owner_id == line.owner_id
                          and (not o.date_from or not line.date_to or o.date_from <= line.date_to)
                          and (not o.date_to or not line.date_from or o.date_to >= line.date_from)
            )
            if overlapping:
                raise ValidationError(
                    "Owner %s already has an overlapping period on this agreement."
                    % line.owner_id.name)

    def _active_in_window(self, window_from, window_to):
        """True when this owner line covers the given window."""
        self.ensure_one()
        if self.date_from and window_to and self.date_from > window_to:
            return False
        if self.date_to and window_from and self.date_to < window_from:
            return False
        return True

    def _sheet_values(self, window_from, window_to):
        """Auto-computed payment components for the given window.

        ONE formula used by both the month sheet (Payments tab) and the
        monthly payment sheet export.
        """
        self.ensure_one()
        ag = self.agreement_id
        window_days = (window_to - window_from).days + 1
        month_days = calendar.monthrange(window_from.year, window_from.month)[1]
        # a rent change in the MIDDLE of the month counts from its own day, not
        # for the whole window: walk the window period by period
        rent = 0.0
        day = window_from
        while day <= window_to:
            period = ag.period_ids.filtered(
                lambda p: p.date_from and p.date_to
                          and p.date_from <= day <= p.date_to)[:1]
            seg_end = min(window_to, period.date_to) if period else window_to
            seg_days = (seg_end - day).days + 1
            rent += self.compute_amount(ag._sheet_period_total(day)) * seg_days / float(month_days)
            day = seg_end + timedelta(days=1)
        rent = round(rent, 2)
        maint = round((self.maintenance_amount or 0.0) * window_days / float(month_days), 2)
        return {
            "rent": rent,
            "maintenance": maint,
            "rent_gst": self._rate_amount(rent, self.rent_gst_pct),
            "maintenance_gst": self._rate_amount(maint, self.maintenance_gst_pct),
            "rent_tds": self._rate_amount(rent, self.rent_tds_pct),
            "maintenance_tds": self._rate_amount(maint, self.maintenance_tds_pct),
        }

    @api.model
    def _rate_amount(self, base_amount, rate_pct):
        if not rate_pct:
            return 0.0
        return round(base_amount * rate_pct / 100.0, 2)

    # ---- item 6: sheet helpers ----------------------------------------
    def _sheet_arrear_upto(self, date_from):
        """Fresh unpaid amount of this owner's earlier rows.
        (Arrear already inside those rows is NOT added again.)"""
        self.ensure_one()
        rows = self.env["rent.payment"].search([
            ("owner_id", "=", self.id),
            ("month_to", "<", date_from),
        ])
        total = sum((r.remaining_amount or 0.0) - (r.arrear or 0.0) for r in rows)
        return total if total > 0 else 0.0

    # ---- item 4: every change is alter-proof (logged + approval mail) --
    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        if not self.env.context.get("rent_approval_skip"):
            for rec in recs:
                if rec.agreement_id:
                    rec.agreement_id._approval_request(
                        extra_note="Changed: owner line created: %s" % (rec.owner_id.name or ""))
        return recs

    def unlink(self):
        for rec in self:
            if rec.agreement_id:
                rec.agreement_id.message_post(
                    body="Owner line deleted: %s" % (rec.owner_id.name or ""),
                    subtype_xmlid="mail.mt_note")
        return super().unlink()

    def write(self, vals):
        res = super().write(vals)
        if not self.env.context.get("rent_approval_skip"):
            for rec in self:
                if rec.agreement_id:
                    rec.agreement_id._approval_request(
                        extra_note="Changed: owner line %s: %s" % (
                            rec.owner_id.name or "", ", ".join(sorted(vals))))
        return res