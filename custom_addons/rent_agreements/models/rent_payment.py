# -*- coding: utf-8 -*-
from odoo import api, fields, models, SUPERUSER_ID, _
from odoo.exceptions import ValidationError


class RentPayment(models.Model):
    """Manual payment log: one row per owner per rent month.

    v2.2 formulas (REVISED — TDS cuts both payables):
        gross     = arrear + rent + rent_gst + maintenance + maintenance_gst
        payable   = gross - rent_tds - maintenance_tds
                    - deduct_refundable - deduct_non_refundable
        actual    = gross - rent_tds - maintenance_tds - deduct_non_refundable
        remaining = actual - amount_paid
    """

    _name = "rent.payment"
    _description = "Rent Payment Log"
    _order = "month_from desc, owner_id, id desc"
    _rec_name = "name"

    agreement_id = fields.Many2one(
        "rent.agreement", string="Agreement", required=True, ondelete="cascade",
        index=True,
    )
    location_id = fields.Many2one(
        related="agreement_id.location_id", store=True, string="Location"
    )
    company_id = fields.Many2one(related="agreement_id.company_id", store=True)
    currency_id = fields.Many2one(related="agreement_id.currency_id")

    owner_id = fields.Many2one(
        "rent.owner.line", string="Owner", required=True,
        domain="[('agreement_id', '=', agreement_id)]", ondelete="restrict",
    )
    owner_name = fields.Char(
        related="owner_id.owner_id.name", store=True, string="Owner Name")

    month_from = fields.Date(string="Rent Month From", tracking=True)
    month_to = fields.Date(string="Rent Month To", tracking=True)
    date_due = fields.Date(string="Due Date", compute="_compute_dates", store=True)

    # v3 columns
    arrear = fields.Monetary("Arrear", currency_field="currency_id", tracking=True)
    rent = fields.Monetary("Rent", currency_field="currency_id", tracking=True)
    rent_gst = fields.Monetary("Rent GST", currency_field="currency_id", tracking=True)
    maintenance = fields.Monetary("Maintenance", currency_field="currency_id", tracking=True)
    maintenance_gst = fields.Monetary("Maintenance GST", currency_field="currency_id", tracking=True)
    rent_tds = fields.Monetary("Rent TDS", currency_field="currency_id", tracking=True)
    maintenance_tds = fields.Monetary("Maintenance TDS", currency_field="currency_id", tracking=True)
    # item 6: deduction split
    deduct_refundable = fields.Monetary(
        "Deduction (Refundable)", currency_field="currency_id", tracking=True,
        help="Temporary hold (e.g. GST not filed). Held now, PAID to the party later.")
    deduct_non_refundable = fields.Monetary(
        "Deduction (Non-Refundable)", currency_field="currency_id", tracking=True,
        help="Never paid to the party (e.g. repair cost cut from the rent).")

    notes = fields.Char("Remarks")

    # items 5/6: computed + locked (never typed)
    payable_amount = fields.Monetary(
        string="Payable Amount", currency_field="currency_id",
        compute="_compute_amounts", store=True,
        help="What we WILL pay: gross - TDS - refundable - non-refundable.")
    actual_payable_amount = fields.Monetary(
        string="Actual Payable Amount", currency_field="currency_id",
        compute="_compute_amounts", store=True,
        help="What we SHOULD pay: gross - TDS - non-refundable.")
    remaining_amount = fields.Monetary(
        string="Remaining Amount", currency_field="currency_id",
        compute="_compute_amounts", store=True,
        help="actual - amount_paid. Positive (+) = still owed to the party.")

    amount_paid = fields.Monetary("Amount Paid", currency_field="currency_id")
    date_paid = fields.Date("Paid On")
    utr = fields.Char("UTR / Cheque No.")
    payment_mode = fields.Selection(
        selection=[
            ("bank", "Bank Transfer / NEFT / RTGS"), ("cheque", "Cheque"),
            ("upi", "UPI"), ("cash", "Cash"), ("other", "Other"),
        ],
        string="Mode", default="bank",
    )
    receipt = fields.Binary(string="Receipt / Proof", attachment=True)
    receipt_filename = fields.Char(string="Receipt Filename")

    # item 6: locked rows from the Mark-as-Paid import
    locked = fields.Boolean(string="Locked (Imported)", default=False, copy=False)

    # link to the per-agreement month sheet (Payments tab); rows created
    # there are auto-computed from the owner-line rates
    monthly_sheet_id = fields.Many2one(
        "rent.monthly.sheet", string="Month Sheet",
        ondelete="set null", index=True, copy=False)

    status = fields.Selection(
        selection=[
            ("pending", "Pending"), ("partial", "Partial"),
            ("paid", "Paid"), ("no_period", "No Period"),
        ],
        string="Status", compute="_compute_status", store=True,
    )
    name = fields.Char(string="Payment", compute="_compute_payment_name", store=True)
    is_overdue = fields.Boolean(
        compute="_compute_is_overdue", store=True,
        help="Unpaid (pending/partial) and the rent month has passed.")

    # fields a locked (imported) row still accepts: the payment itself and the
    # technical links. Everything else is frozen once the sheet is imported.
    LOCKED_ROW_ALLOWED = {"amount_paid", "date_paid", "utr", "locked", "monthly_sheet_id"}

    # ------------------------------------------------------------------
    # compute
    # ------------------------------------------------------------------
    @api.depends("month_from", "agreement_id.due_day")
    def _compute_dates(self):
        for rec in self:
            if rec.month_from:
                first = rec.month_from.replace(day=1)
                due = min(max(rec.agreement_id.due_day or 1, 1), 28)
                rec.date_due = first.replace(day=due)
            else:
                rec.date_due = False

    @api.depends("arrear", "rent", "rent_gst", "maintenance", "maintenance_gst",
                 "rent_tds", "maintenance_tds", "deduct_refundable",
                 "deduct_non_refundable", "amount_paid")
    def _compute_amounts(self):
        for rec in self:
            gross = (rec.arrear + rec.rent + rec.rent_gst
                     + rec.maintenance + rec.maintenance_gst)
            tds = rec.rent_tds + rec.maintenance_tds
            rec.payable_amount = (gross - tds - rec.deduct_refundable
                                  - rec.deduct_non_refundable)
            rec.actual_payable_amount = (gross - tds - rec.deduct_non_refundable)
            rec.remaining_amount = rec.actual_payable_amount - rec.amount_paid

    @api.depends("amount_paid", "remaining_amount", "month_from")
    def _compute_status(self):
        for rec in self:
            if not rec.month_from:
                rec.status = "no_period"
            elif rec.remaining_amount <= 0.01 and rec.amount_paid > 0:
                rec.status = "paid"
            elif rec.amount_paid > 0:
                rec.status = "partial"
            else:
                rec.status = "pending"

    @api.depends("status", "month_to")
    def _compute_is_overdue(self):
        today = fields.Date.context_today(self)
        for rec in self:
            rec.is_overdue = bool(
                rec.status in ("pending", "partial")
                and rec.month_to and rec.month_to < today
            )

    @api.model
    def _cron_refresh_is_overdue(self):
        """'Today' moves, a stored computed field does not — refresh the flag."""
        recs = self.search([("month_to", "!=", False)])
        recs._compute_is_overdue()
        recs.flush_recordset(["is_overdue"])

    @api.depends("owner_name", "month_from", "location_id")
    def _compute_payment_name(self):
        for rec in self:
            month_label = rec.month_from.strftime("%b %Y") if rec.month_from else "?"
            rec.name = "%s — %s — %s" % (
                rec.owner_name or "?", month_label, rec.location_id.name or "")

    # ------------------------------------------------------------------
    # constraints
    # ------------------------------------------------------------------
    @api.constrains("month_from", "month_to")
    def _check_dates(self):
        for rec in self:
            if not rec.month_from or not rec.month_to:
                raise ValidationError(_("Rent Month From and Rent Month To are required."))
            if rec.month_to < rec.month_from:
                raise ValidationError(_("Rent Month To cannot be before Rent Month From."))

    @api.constrains("agreement_id", "owner_id", "month_from", "month_to")
    def _check_unique_month_owner(self):
        for rec in self:
            if not rec.month_from:
                continue
            dup = self.search_count([
                ("agreement_id", "=", rec.agreement_id.id),
                ("owner_id", "=", rec.owner_id.id),
                ("month_from", "=", rec.month_from),
                ("month_to", "=", rec.month_to),
                ("id", "!=", rec.id),
            ])
            if dup:
                raise ValidationError(_(
                    "A payment row for %s — %s already exists for this agreement.")
                    % (rec.owner_name or "", rec.month_from.strftime("%B %Y")))

    @api.constrains("owner_id", "agreement_id")
    def _check_owner_belongs(self):
        for rec in self:
            if rec.owner_id and rec.owner_id.agreement_id != rec.agreement_id:
                raise ValidationError(_("The selected owner does not belong to this agreement."))

    # ------------------------------------------------------------------
    # item 6: locked rows (Mark-as-Paid import)
    # ------------------------------------------------------------------
    def write(self, vals):
        for rec in self:
            if rec.locked and not self.env.su and self.env.user.id != SUPERUSER_ID:
                if set(vals) - self.LOCKED_ROW_ALLOWED:
                    raise ValidationError(_(
                        "This payment row is locked (imported from a payment "
                        "sheet). Only Amount Paid, Paid On and UTR can be updated."))
        res = super().write(vals)
        if {"month_from", "month_to"} & set(vals):
            # window changed on an auto-computed month-sheet row -> recompute
            for rec in self:
                if rec.monthly_sheet_id and not rec.locked and rec.month_from and rec.month_to:
                    comp = rec.owner_id._sheet_values(rec.month_from, rec.month_to)
                    rec.with_context(rent_approval_skip=True).write(comp)
        return res

    def unlink(self):
        for rec in self:
            if rec.locked and not self.env.su and self.env.user.id != SUPERUSER_ID:
                raise ValidationError(_(
                    "Locked payment rows (from the Mark-as-Paid import) cannot be deleted."))
        return super().unlink()