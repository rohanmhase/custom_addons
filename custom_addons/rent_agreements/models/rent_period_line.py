# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class RentPeriodLine(models.Model):
    _name = "rent.period.line"
    _description = "Rent Period (Period-wise Rent)"
    _order = "date_from"
    _rec_name = "date_from"

    agreement_id = fields.Many2one(
        "rent.agreement", required=True, ondelete="cascade", index=True
    )
    company_id = fields.Many2one(related="agreement_id.company_id", store=True)
    currency_id = fields.Many2one(related="agreement_id.currency_id")

    date_from = fields.Date(string="From", required=True)
    date_to = fields.Date(string="To", required=True)
    # TOTAL monthly rent for ALL owners during this period
    monthly_rent = fields.Monetary(string="Total Monthly Rent", currency_field="currency_id", required=True)
    note = fields.Char(string="Note (e.g. 10% escalation)")

    @api.constrains("date_from", "date_to")
    def _check_dates(self):
        for line in self:
            if line.date_from and line.date_to and line.date_to < line.date_from:
                raise ValidationError("Period end date cannot be before start date.")

    # ---- guardrails ------------------------------------------------------
    @api.constrains("monthly_rent")
    def _check_monthly_rent(self):
        for rec in self:
            if rec.monthly_rent and rec.monthly_rent < 0:
                raise ValidationError("Monthly Rent cannot be negative.")

    @api.constrains("date_from", "date_to", "agreement_id")
    def _check_period_in_agreement(self):
        for rec in self:
            ag = rec.agreement_id
            if not ag or not rec.date_from or not rec.date_to:
                continue
            if (ag.date_start and rec.date_from < ag.date_start) or \
                    (ag.date_end and rec.date_to > ag.date_end):
                raise ValidationError(
                    "Rent period %s → %s must fall inside the agreement dates (%s → %s)."
                    % (rec.date_from, rec.date_to, ag.date_start, ag.date_end))

    @api.constrains("date_from", "date_to", "agreement_id")
    def _check_overlap(self):
        for line in self:
            if not line.agreement_id or not line.date_from or not line.date_to:
                continue
            overlapping = line.agreement_id.period_ids.filtered(
                lambda p: p.id != line.id
                and p.date_from and p.date_to
                and p.date_from <= line.date_to
                and p.date_to >= line.date_from
            )
            if overlapping:
                raise ValidationError(
                    "Rent periods overlap: %s → %s conflicts with %s → %s."
                    % (
                        line.date_from, line.date_to,
                        overlapping[0].date_from, overlapping[0].date_to,
                    )
                )

    # ---- item 4: every change is alter-proof ---------------------------
    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        if not self.env.context.get("rent_approval_skip"):
            for rec in recs:
                if rec.agreement_id:
                    rec.agreement_id._approval_request(
                        extra_note="Changed: rent period created: %s → %s"
                                   % (rec.date_from, rec.date_to))
        return recs

    def write(self, vals):
        res = super().write(vals)
        if not self.env.context.get("rent_approval_skip"):
            for rec in self:
                if rec.agreement_id:
                    rec.agreement_id._approval_request(
                        extra_note="Changed: rent period %s → %s: %s" % (
                            rec.date_from, rec.date_to, ", ".join(sorted(vals))))
        return res

    def unlink(self):
        for rec in self:
            if rec.agreement_id:
                rec.agreement_id.message_post(
                    body="Rent period deleted: %s → %s" % (rec.date_from, rec.date_to),
                    subtype_xmlid="mail.mt_note")
        return super().unlink()