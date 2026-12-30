# -*- coding: utf-8 -*-
import calendar
import logging
from datetime import date

from odoo import api, fields, models
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)


class RentAgreement(models.Model):
    _name = "rent.agreement"
    _description = "Rent Agreement"
    _inherit = ["mail.thread", "mail.activity.mixin", "rent.reminder.mixin", "rent.approval.mixin",
                "chatter.toggle.mixin", "rent.soft.delete.mixin"]
    _order = "date_end desc, id desc"
    _rec_name = "name"

    name = fields.Char(
        string="Agreement", required=True, copy=False,
        help="Agreement number, entered manually (no auto-sequence).",
    )
    location_id = fields.Many2one(
        "rent.location", string="Location", required=True, tracking=True, index=True
    )

    date_start = fields.Date(string="Start Date", required=True, tracking=True)
    date_end = fields.Date(string="End Date", required=True, tracking=True)

    state = fields.Selection(
        selection=[
            ("draft", "Draft"),
            ("running", "Running"),
            ("expired", "Expired"),
            ("terminated", "Terminated"),
        ],
        string="Status", default="draft", tracking=True, copy=False,
    )
    due_day = fields.Integer(
        string="Rent Due Day", default=5,
        help="Day of the month the rent is due (used for 'Due Date' on payment rows).",
    )
    deposit_amount = fields.Monetary(
        string="Deposit Amount", currency_field="currency_id", tracking=True,
        help="Security deposit received for this property.")

    # ---- month sheet (Payments tab) ----------------------------------
    sheet_month = fields.Selection(
        selection="_sheet_month_selection", string="Month",
        default=lambda self: str(fields.Date.context_today(self).month))
    sheet_year = fields.Selection(
        selection="_sheet_year_selection", string="Year",
        default=lambda self: str(fields.Date.context_today(self).year))
    sheet_date_from = fields.Date(string="From", compute="_compute_sheet_window")
    sheet_date_to = fields.Date(string="To", compute="_compute_sheet_window")
    monthly_sheet_ids = fields.One2many(
        "rent.monthly.sheet", "agreement_id", string="Month Sheets")
    sheet_state = fields.Selection(
        [("draft", "Draft"), ("confirmed", "Confirmed")],
        string="Month Status", compute="_compute_sheet_meta")
    sheet_on_hold = fields.Boolean(string="On Hold", compute="_compute_sheet_meta")
    sheet_is_frozen = fields.Boolean(compute="_compute_sheet_meta")
    sheet_note = fields.Char(
        string="Remarks", compute="_compute_sheet_meta", inverse="_inverse_sheet_note")
    sheet_line_ids = fields.One2many(
        "rent.payment", "agreement_id", string="Month Rows",
        compute="_compute_sheet_lines", inverse="_inverse_sheet_lines")
    currency_id = fields.Many2one(
        "res.currency", string="Currency", required=True,
        default=lambda self: self.env.company.currency_id,
    )
    company_id = fields.Many2one(
        "res.company", string="Company", required=True,
        default=lambda self: self.env.company,
    )

    owner_ids = fields.One2many("rent.owner.line", "agreement_id", string="Owners")
    period_ids = fields.One2many("rent.period.line", "agreement_id", string="Rent Periods")
    payment_ids = fields.One2many("rent.payment", "agreement_id", string="Payments")

    # ---- computed summary -------------------------------------------------
    owner_count = fields.Integer(compute="_compute_summary")
    period_amount_total = fields.Monetary(
        string="Current Period Rent (Total)", compute="_compute_summary",
        currency_field="currency_id",
    )
    owners_amount_total = fields.Monetary(
        string="Owners Share (Current Period)", compute="_compute_summary",
        currency_field="currency_id",
    )
    current_period_label = fields.Char(compute="_compute_summary")
    split_difference = fields.Monetary(compute="_compute_summary", currency_field="currency_id")
    split_warning = fields.Boolean(compute="_compute_summary")
    split_warning_msg = fields.Char(compute="_compute_summary")

    payment_count = fields.Integer(compute="_compute_payment_stats")
    paid_amount = fields.Monetary(compute="_compute_payment_stats", currency_field="currency_id")
    unpaid_amount = fields.Monetary(compute="_compute_payment_stats", currency_field="currency_id")

    note = fields.Text(string="Notes")

    # ---------------------------------------------------------------------
    # fetch locations automatically when a form opens / record is created
    # ---------------------------------------------------------------------
    @api.model
    def default_get(self, fields_list):
        if "location_id" in fields_list and not self.env.context.get("ra_skip_location_sync"):
            try:
                with self.env.cr.savepoint():
                    self.env["rent.location"].sudo()._sync_from_sources()
            except Exception:  # never block the form because of a fetch problem
                _logger.exception("Location auto-fetch failed (ignored)")
        return super().default_get(fields_list)

    # ---------------------------------------------------------------------
    # compute
    # ---------------------------------------------------------------------
    def _get_relevant_period(self):
        """Period covering today, else the first upcoming, else the last one."""
        self.ensure_one()
        today = fields.Date.context_today(self)
        periods = self.period_ids.filtered(lambda p: p.date_from and p.date_to)
        covering = periods.filtered(lambda p: p.date_from <= today <= p.date_to)[:1]
        if covering:
            return covering
        upcoming = periods.filtered(lambda p: p.date_from > today).sorted("date_from")[:1]
        if upcoming:
            return upcoming
        return periods.sorted("date_to")[-1:] if periods else periods.browse()

    @api.depends(
        "owner_ids", "owner_ids.split_type", "owner_ids.fixed_amount", "owner_ids.percent",
        "owner_ids.date_from", "owner_ids.date_to", "date_start", "date_end",
        "period_ids", "period_ids.monthly_rent", "period_ids.date_from", "period_ids.date_to",
    )
    def _compute_summary(self):
        for rec in self:
            rec.owner_count = len(rec.owner_ids)
            period = rec._get_relevant_period()
            total = period.monthly_rent if period else 0.0
            owners_total = rec._owners_share_in_period(period, total)
            rec.period_amount_total = total
            rec.owners_amount_total = owners_total
            rec.current_period_label = (
                "%s → %s" % (period.date_from, period.date_to) if period else ""
            )
            diff = owners_total - total
            rec.split_difference = diff
            has_split_problem = bool(period) and bool(rec.owner_ids) and abs(diff) > 0.5
            rec.split_warning = has_split_problem
            if has_split_problem:
                rec.split_warning_msg = (
                        "Owner shares total %s but the period rent is %s (difference %s). "
                        "Fix the owner amounts or the period rent."
                        % (
                            self._fmt(owners_total, rec.currency_id),
                            self._fmt(total, rec.currency_id),
                            self._fmt(diff, rec.currency_id),
                        )
                )
            else:
                rec.split_warning_msg = False

    def _owners_share_in_period(self, period, period_total):
        """What the owners actually get out of this period, day by day.

        Owners with their own Owner From / Owner To windows are prorated, so a
        mid-term hand-over (one owner until the 15th, the next from the 16th)
        adds up to ONE rent instead of counting the rent twice. Owners who
        genuinely overlap on the same days are still added up — that IS the
        error worth showing.
        """
        self.ensure_one()
        if not period or not self.owner_ids:
            return 0.0
        d_from = max(period.date_from, self.date_start) if self.date_start else period.date_from
        d_to = min(period.date_to, self.date_end) if self.date_end else period.date_to
        if d_from > d_to:
            return 0.0
        total_days = (d_to - d_from).days + 1
        share = 0.0
        for owner in self.owner_ids:
            start = max(d_from, owner.date_from) if owner.date_from else d_from
            end = min(d_to, owner.date_to) if owner.date_to else d_to
            if start > end:
                continue
            days = (end - start).days + 1
            share += owner.compute_amount(period_total) * days / float(total_days)
        return share

    @staticmethod
    def _fmt(amount, currency):
        return "%.2f %s" % (amount, currency.name if currency else "")

    @api.depends("payment_ids", "payment_ids.remaining_amount", "payment_ids.amount_paid")
    def _compute_payment_stats(self):
        for rec in self:
            payments = rec.payment_ids
            rec.payment_count = len(payments)
            rec.paid_amount = sum(payments.mapped("amount_paid"))
            # each month's arrear already contains the older unpaid months, so only
            # the LAST row of every owner is counted — otherwise dues count twice
            unpaid = 0.0
            for owner in payments.mapped("owner_id"):
                last = payments.filtered(
                    lambda p, o=owner: p.owner_id == o).sorted("month_from")[-1:]
                unpaid += max(last.remaining_amount, 0.0)
            rec.unpaid_amount = unpaid

    # ---------------------------------------------------------------------
    # constraints
    # ---------------------------------------------------------------------
    @api.constrains("name")
    def _check_rent_no_unique(self):
        for rec in self:
            if not rec.name:
                continue
            dup = self.with_context(active_test=True).search(
                [("name", "=", rec.name), ("id", "!=", rec.id)], limit=1)
            if dup:
                raise ValidationError(
                    "Rent No. '%s' is already used by another active agreement." % rec.name)

    @api.constrains("deposit_amount")
    def _check_deposit_amount(self):
        for rec in self:
            if rec.deposit_amount and rec.deposit_amount < 0:
                raise ValidationError("Deposit Amount cannot be negative.")

    @api.constrains("date_start", "date_end")
    def _check_dates(self):
        for rec in self:
            if rec.date_start and rec.date_end and rec.date_end < rec.date_start:
                raise ValidationError("Agreement end date cannot be before the start date.")

    @api.constrains("due_day")
    def _check_due_day(self):
        for rec in self:
            if not (1 <= rec.due_day <= 31):
                raise ValidationError("Rent due day must be between 1 and 31.")

    # ---------------------------------------------------------------------
    # state actions
    # ---------------------------------------------------------------------
    def action_confirm(self):
        for rec in self:
            if rec.state != "draft":
                raise UserError("Only draft agreements can be confirmed.")
            if not rec.owner_ids:
                raise UserError(
                    "Add at least one owner before confirming the agreement %s." % rec.name
                )
            if not rec.period_ids:
                raise UserError(
                    "Add at least one rent period before confirming the agreement %s." % rec.name
                )
        self.write({"state": "running"})
        return True

    def action_terminate(self):
        for rec in self:
            if rec.state != "running":
                raise UserError("Only running agreements can be terminated.")
        self.write({"state": "terminated"})
        return True

    def action_reset_to_draft(self):
        self.write({"state": "draft"})
        return True

    def _mark_expired(self):
        # cron-driven expiry must apply directly (not staged for approval)
        self.with_context(ra_apply_direct=True).write({"state": "expired"})

    # ---- smart buttons ----
    def action_open_payments(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": "Rent Payments — %s" % self.name,
            "res_model": "rent.payment",
            "view_mode": "tree,form",
            "domain": [("agreement_id", "=", self.id)],
            "context": {"default_agreement_id": self.id},
        }

    def action_open_renew_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": "Renew Agreement",
            "res_model": "rent.renew.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_agreement_id": self.id},
        }

    # ---------------------------------------------------------------------
    # reminder mixin implementation
    # ---------------------------------------------------------------------
    def _get_expiry_date(self):
        return self.date_end

    @api.model
    def _reminder_state_value(self):
        return "running"

    def _get_reminder_subject_label(self):
        return "Rent agreement"

    def _get_reminder_template(self):
        return self.env.ref("rent_agreements.mail_template_rent_expiry", raise_if_not_found=False)

    # ---- item 3: S3 documents (never Odoo filestore/DB) ---------------
    s3_attachment_ids = fields.One2many("rent.s3.attachment", "res_id",
                                        string="Documents (S3)",
                                        domain=[("res_model", "=", "rent.agreement")])
    s3_attachment_count = fields.Integer(compute="_compute_s3_attachment_count")

    def _compute_s3_attachment_count(self):
        for rec in self:
            rec.s3_attachment_count = self.env["rent.s3.attachment"].search_count([
                ("res_model", "=", "rent.agreement"), ("res_id", "=", rec.id)])

    def action_open_attachments(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": "Documents (S3)",
                "res_model": "rent.s3.attachment", "view_mode": "tree,form",
                "domain": [("res_model", "=", "rent.agreement"), ("res_id", "=", self.id)],
                "context": {"default_res_model": "rent.agreement", "default_res_id": self.id}}

    # ---- item 4: approval details (name & location only) --------------
    def _get_approval_details(self):
        self.ensure_one()
        return "Agreement: %s | Location: %s" % (
            self.name or "-", self.location_id.name or "-")

    def _sheet_period_total(self, for_date):
        """Total monthly rent of the period covering for_date (item 6)."""
        self.ensure_one()
        periods = self.period_ids.filtered(lambda p: p.date_from and p.date_to)
        covering = periods.filtered(
            lambda p: p.date_from <= for_date <= p.date_to)[:1]
        if covering:
            return covering.monthly_rent
        earlier = periods.filtered(lambda p: p.date_from <= for_date).sorted("date_from")
        return earlier[-1].monthly_rent if earlier else 0.0

    # -----------------------------------------------------------------
    # month sheet (Payments tab): month + year selector, image-style
    # sections rendered from the payment rows of the selected month
    # -----------------------------------------------------------------
    @api.model
    def _sheet_month_selection(self):
        return [(str(i), name) for i, name in enumerate(calendar.month_name) if i]

    @api.model
    def _sheet_year_selection(self):
        this_year = fields.Date.context_today(self).year
        return [(str(y), str(y)) for y in range(this_year - 2, this_year + 8)]

    def _sheet_window(self):
        self.ensure_one()
        today = fields.Date.context_today(self)
        try:
            year = int(self.sheet_year or today.year)
            month = int(self.sheet_month or today.month)
        except (TypeError, ValueError):
            year, month = today.year, today.month
        date_from = date(year, month, 1)
        date_to = date(year, month, calendar.monthrange(year, month)[1])
        return date_from, date_to

    @api.depends("sheet_month", "sheet_year")
    def _compute_sheet_window(self):
        for rec in self:
            rec.sheet_date_from, rec.sheet_date_to = rec._sheet_window()

    def _get_month_sheet(self, create=False):
        """The month sheet of the month shown in the selectors.

        Matches any sheet that COVERS that month (not only one starting on the
        1st) and always takes the oldest one, so the
        Confirm / Hold / Unlock buttons and the fields on the form can never
        look at two different records.
        """
        self.ensure_one()
        date_from, date_to = self._sheet_window()
        sheet = self.env["rent.monthly.sheet"].search([
            ("agreement_id", "=", self.id),
            ("date_from", "<=", date_to),
            ("date_to", ">=", date_from),
        ], order="id", limit=1)
        if not sheet and create:
            sheet = self.env["rent.monthly.sheet"].create({
                "agreement_id": self.id,
                "date_from": date_from,
                "date_to": date_to,
            })
        return sheet

    @api.depends("sheet_month", "sheet_year", "monthly_sheet_ids.state",
                 "monthly_sheet_ids.on_hold", "monthly_sheet_ids.note",
                 "monthly_sheet_ids.is_frozen")
    def _compute_sheet_meta(self):
        for rec in self:
            sheet = rec._get_month_sheet()
            rec.sheet_state = sheet.state if sheet else False
            rec.sheet_on_hold = sheet.on_hold if sheet else False
            rec.sheet_is_frozen = sheet.is_frozen if sheet else False
            rec.sheet_note = sheet.note if sheet else False

    def _inverse_sheet_note(self):
        for rec in self:
            sheet = rec._get_month_sheet(create=bool(rec.sheet_note))
            if sheet:
                sheet.note = rec.sheet_note

    @api.depends("sheet_month", "sheet_year", "payment_ids",
                 "payment_ids.month_from", "payment_ids.month_to")
    def _compute_sheet_lines(self):
        """Only the rows inside the selected month's window."""
        for rec in self:
            date_from, date_to = rec._sheet_window()
            rec.sheet_line_ids = rec.payment_ids.filtered(
                lambda r: r.month_from and r.month_to
                          and r.month_from <= date_to and r.month_to >= date_from)

    def _inverse_sheet_lines(self):
        """Nothing to store: the rows ARE rent.payment records and Odoo writes
        the edited values straight onto them (an inverse is required for the
        computed One2many to be editable, the work is already done)."""
        return

    def action_open_month_sheet(self):
        """Materialise the payment rows of the selected month below."""
        for rec in self:
            rec._get_month_sheet(create=True)._ensure_lines()
        return True

    def action_confirm_month_sheet(self):
        for rec in self:
            sheet = rec._get_month_sheet()
            if not sheet:
                raise UserError("Open the month first (Open button).")
            sheet.action_confirm()
        return True

    def action_hold_month_sheet(self):
        for rec in self:
            sheet = rec._get_month_sheet()
            if not sheet:
                raise UserError("Open the month first (Open button).")
            sheet.action_hold()
        return True

    def action_unlock_sheet(self):
        """Payments tab: unlock the confirmed month shown in the selectors."""
        self.ensure_one()
        sheet = self._get_month_sheet()
        if not sheet or sheet.state != "confirmed":
            raise UserError(_("No confirmed month to unlock."))
        return sheet.action_unlock()

    def action_release_month_sheet(self):
        for rec in self:
            sheet = rec._get_month_sheet()
            if sheet:
                sheet.action_release_hold()
        return True
