# -*- coding: utf-8 -*-
import logging

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError

_logger = logging.getLogger(__name__)


class RentLicense(models.Model):
    _name = "rent.license"
    _description = "Licence"
    _inherit = ["mail.thread", "mail.activity.mixin", "rent.reminder.mixin", "chatter.toggle.mixin",
                "rent.soft.delete.mixin"]
    _order = "date_end desc, id desc"
    _rec_name = "display_label"

    ref = fields.Char(
        string="Reference", required=True, copy=False, readonly=True,
        default=lambda self: self.env["ir.sequence"].next_by_code("rent.license") or "/",
    )
    name = fields.Char(string="Licence Name", required=True, tracking=True,
                       help="e.g. FSSAI Licence, Shop & Establishment, Drug Licence")
    license_number = fields.Char(string="Licence Number", tracking=True)
    issuing_authority = fields.Char(string="Issuing Authority")
    location_id = fields.Many2one(
        "rent.location", string="Location", required=True, tracking=True, index=True
    )

    date_start = fields.Date(string="Start Date", required=True, tracking=True)
    date_end = fields.Date(string="End Date", required=True, tracking=True)

    state = fields.Selection(
        selection=[
            ("draft", "Draft"),
            ("active", "Active"),
            ("expired", "Expired"),
        ],
        string="Status", default="draft", tracking=True, copy=False,
    )

    payment_ids = fields.One2many("rent.license.payment", "license_id", string="Payments")
    amount_total = fields.Monetary(
        string="Total Paid Fees", compute="_compute_amount_total", currency_field="currency_id"
    )
    last_payment_date = fields.Date(compute="_compute_amount_total")
    payment_count = fields.Integer(compute="_compute_amount_total")

    currency_id = fields.Many2one(
        "res.currency", string="Currency", required=True,
        default=lambda self: self.env.company.currency_id,
    )
    company_id = fields.Many2one(
        "res.company", string="Company", required=True,
        default=lambda self: self.env.company,
    )
    note = fields.Text(string="Notes")

    display_label = fields.Char(string="Licence", compute="_compute_display_label", store=True)

    # ---- item 3: S3 documents (never Odoo filestore/DB) ---------------
    s3_attachment_ids = fields.One2many("rent.s3.attachment", "res_id",
                                        string="Documents (S3)",
                                        domain=[("res_model", "=", "rent.license")])
    s3_attachment_count = fields.Integer(compute="_compute_s3_attachment_count")

    def _compute_s3_attachment_count(self):
        for rec in self:
            rec.s3_attachment_count = self.env["rent.s3.attachment"].search_count([
                ("res_model", "=", "rent.license"), ("res_id", "=", rec.id)])

    def action_open_attachments(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": "Documents (S3)",
                "res_model": "rent.s3.attachment", "view_mode": "tree,form",
                "domain": [("res_model", "=", "rent.license"), ("res_id", "=", self.id)],
                "context": {"default_res_model": "rent.license", "default_res_id": self.id}}

    @api.model
    def default_get(self, fields_list):
        if "location_id" in fields_list and not self.env.context.get("ra_skip_location_sync"):
            try:
                self.env["rent.location"].sudo()._sync_from_sources()
            except Exception:  # never block the form because of a fetch problem
                _logger.exception("Location auto-fetch failed (ignored)")
        return super().default_get(fields_list)

    @api.depends("name", "location_id", "license_number")
    def _compute_display_label(self):
        for rec in self:
            parts = [p for p in (rec.name, rec.location_id.name) if p]
            rec.display_label = " / ".join(parts) if parts else rec.ref or "Licence"

    @api.depends("payment_ids", "payment_ids.amount", "payment_ids.date")
    def _compute_amount_total(self):
        for rec in self:
            rec.amount_total = sum(rec.payment_ids.mapped("amount"))
            rec.payment_count = len(rec.payment_ids)
            dates = rec.payment_ids.mapped("date")
            rec.last_payment_date = max(dates) if dates else False

    # ---- guardrails ------------------------------------------------------
    @api.constrains("name", "location_id", "date_start", "date_end")
    def _check_licence_name_unique(self):
        for rec in self:
            if not rec.name or not rec.location_id:
                continue
            dom = [("id", "!=", rec.id), ("name", "=", rec.name),
                   ("location_id", "=", rec.location_id.id)]
            if "active" in rec._fields:
                dom.append(("active", "=", True))
            for o in self.with_context(active_test=True).search(dom):
                if rec.date_start and o.date_end and rec.date_start >= o.date_end:
                    continue
                if rec.date_end and o.date_start and rec.date_end <= o.date_start:
                    continue
                raise ValidationError(_(
                    "Licence '%s' already exists for this location in an overlapping "
                    "period. Use different dates or a different name.") % rec.name)

    @api.constrains("date_start", "date_end")
    def _check_dates(self):
        for rec in self:
            if rec.date_start and rec.date_end and rec.date_end < rec.date_start:
                raise ValidationError(_("Licence end date cannot be before the start date."))

    def action_activate(self):
        self.write({"state": "active"})
        return True

    def action_reset_to_draft(self):
        self.write({"state": "draft"})
        return True

    def _mark_expired(self):
        self.write({"state": "expired"})

    def action_open_renew_wizard(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": "Renew Licence",
            "res_model": "rent.license.renew.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_license_id": self.id},
        }

    # ---------------------------------------------------------------------
    # reminder mixin implementation
    # ---------------------------------------------------------------------
    def _get_expiry_date(self):
        return self.date_end

    @api.model
    def _reminder_state_value(self):
        return "active"

    def _get_reminder_subject_label(self):
        return "Licence"

    def _get_reminder_template(self):
        return self.env.ref("rent_agreements.mail_template_license_expiry", raise_if_not_found=False)


class RentLicensePayment(models.Model):
    _name = "rent.license.payment"
    _description = "Licence Payment"
    _order = "date desc, id desc"
    _rec_name = "date"

    license_id = fields.Many2one(
        "rent.license", string="Licence", required=True, ondelete="cascade", index=True
    )
    company_id = fields.Many2one(related="license_id.company_id", store=True)
    currency_id = fields.Many2one(related="license_id.currency_id")

    date = fields.Date(string="Payment Date", required=True)
    amount = fields.Monetary(string="Amount", required=True, currency_field="currency_id")
    utr = fields.Char(string="UTR / Receipt No.")
    payment_mode = fields.Selection(
        selection=[
            ("bank", "Bank Transfer / NEFT / RTGS"),
            ("cheque", "Cheque / DD"),
            ("upi", "UPI"),
            ("cash", "Cash"),
            ("other", "Other"),
        ],
        string="Mode", default="bank",
    )
    receipt = fields.Binary(string="Receipt / Proof", attachment=True)
    receipt_filename = fields.Char(string="Receipt Filename")
    note = fields.Char(string="Note")
