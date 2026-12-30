# -*- coding: utf-8 -*-
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import ValidationError


class RentRenewWizard(models.TransientModel):
    _name = "rent.renew.wizard"
    _description = "Renew Rent Agreement"

    agreement_id = fields.Many2one("rent.agreement", required=True, ondelete="cascade")
    agreement_name = fields.Char(related="agreement_id.name", string="Current Agreement")
    location_id = fields.Many2one(related="agreement_id.location_id")
    old_date_start = fields.Date(related="agreement_id.date_start")
    old_date_end = fields.Date(related="agreement_id.date_end")

    new_date_start = fields.Date(string="New Start Date", required=True)
    new_date_end = fields.Date(string="New End Date", required=True)
    escalation_percent = fields.Float(
        string="Escalation %", digits=(5, 2),
        help="Applied to period rents and fixed owner amounts. Percent-based owners follow the period automatically.",
    )
    due_day = fields.Integer(
        related="agreement_id.due_day", readonly=False, string="Rent Due Day"
    )

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if res.get("agreement_id"):
            agreement = self.env["rent.agreement"].browse(res["agreement_id"]).exists()
            if agreement:
                if agreement.date_end and "new_date_start" in fields_list:
                    # the day AFTER the current term ends — not the last day of it
                    res.setdefault("new_date_start", agreement.date_end + timedelta(days=1))
                if "due_day" in fields_list:
                    res.setdefault("due_day", agreement.due_day)
        return res

    def action_renew(self):
        self.ensure_one()
        agreement = self.agreement_id
        if self.new_date_end < self.new_date_start:
            raise ValidationError("New end date cannot be before the new start date.")
        if agreement.date_end and self.new_date_start < agreement.date_end:
            raise ValidationError(
                "New start date (%s) cannot be before the current end date (%s)."
                % (self.new_date_start, agreement.date_end)
            )

        factor = 1.0 + (self.escalation_percent or 0.0) / 100.0

        # owners copied; fixed amounts escalated, % shares kept
        owner_commands = []
        for line in agreement.owner_ids:
            if line.date_to:
                continue  # filled = owner replaced/left -> not carried into the renewal (fix 12)
            owner_commands.append(
                {
                    "owner_id": line.owner_id.id,
                    "split_type": line.split_type,
                    "fixed_amount": line.fixed_amount * factor if line.split_type == "fixed" else 0.0,
                    "percent": line.percent,
                    "maintenance_amount": line.maintenance_amount or 0.0,
                    "rent_gst_pct": line.rent_gst_pct,
                    "rent_tds_pct": line.rent_tds_pct,
                    "maintenance_tds_pct": line.maintenance_tds_pct,
                    "maintenance_gst_pct": line.maintenance_gst_pct,
                }
            )

        # ONE period for the whole new term, at the last period's rent (+ escalation).
        # Shifting every old period forward piled several rows onto the same dates,
        # which raised "Rent periods overlap: <dates> conflicts with <the same dates>".
        last_period = agreement.period_ids.filtered("date_from").sorted("date_from")[-1:]
        base_rent = last_period.monthly_rent if last_period else 0.0
        period_commands = [(0, 0, {
            "date_from": self.new_date_start,
            "date_to": self.new_date_end,
            "monthly_rent": round(base_rent * factor, 2),
            "note": "Renewal of %s" % agreement.name,
        })]

        new_agreement = self.env["rent.agreement"].create(
            {
                "name": "%s (Renewal)" % (agreement.name or ""),
                "location_id": agreement.location_id.id,
                "date_start": self.new_date_start,
                "date_end": self.new_date_end,
                "due_day": self.due_day or agreement.due_day,
                "deposit_amount": agreement.deposit_amount,
                "currency_id": agreement.currency_id.id,
                "company_id": agreement.company_id.id,
                "reminder_thresholds": agreement.reminder_thresholds,
                "recipient_mode": agreement.recipient_mode,
                "recipient_ids": [(6, 0, agreement.recipient_ids.ids)],
                "note": "Renewal of %s." % agreement.name,
                "owner_ids": [(0, 0, v) for v in owner_commands],
                "period_ids": period_commands,
            }
        )
        agreement.message_post(
            body="Renewal draft created: %s (escalation %s%%)."
            % (new_agreement.name, self.escalation_percent or 0),
        )
        return {
            "type": "ir.actions.act_window",
            "name": "Renewed Agreement",
            "res_model": "rent.agreement",
            "res_id": new_agreement.id,
            "view_mode": "form",
        }