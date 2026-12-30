# -*- coding: utf-8 -*-
import re

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class RentOwner(models.Model):
    _name = "rent.owner"
    _description = "Rent Owner"
    _inherit = ["mail.thread", "mail.activity.mixin", "rent.approval.mixin", "chatter.toggle.mixin", "rent.soft.delete.mixin"]
    _order = "name"

    name = fields.Char(string="Owner Name", required=True, tracking=True)
    pan = fields.Char(string="PAN No", tracking=True)
    gst_number = fields.Char(string="GST No", tracking=True)
    gst_effective_from = fields.Date(string="GST with effect from", tracking=True)
    state_id = fields.Many2one("res.country.state", string="State", tracking=True)

    # item 4: banking details
    account_holder = fields.Char("Account Holder Name", tracking=True)
    account_no = fields.Char("Account Number", tracking=True)
    ifsc_code = fields.Char("IFSC Code", tracking=True)
    bank_name = fields.Char("Bank Name", tracking=True)

    # item 3: S3 documents (never Odoo filestore)
    s3_attachment_ids = fields.One2many("rent.s3.attachment", "res_id",
                                        string="Documents (S3)",
                                        domain=[("res_model", "=", "rent.owner")])
    s3_attachment_count = fields.Integer(compute="_compute_s3_attachment_count")

    _sql_constraints = [
        ("pan_uniq", "unique(pan)", "PAN number must be unique."),
    ]

    # codes are always compared and stored in CAPITALS, otherwise
    # "abcde1234f" and "ABCDE1234F" pass the unique index as two owners
    CODE_FIELDS = ("pan", "gst_number", "ifsc_code")

    @api.model
    def _normalise_codes(self, vals):
        for fname in self.CODE_FIELDS:
            if vals.get(fname):
                vals[fname] = str(vals[fname]).strip().upper()
        return vals

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            self._normalise_codes(vals)
        return super().create(vals_list)

    def write(self, vals):
        self._normalise_codes(vals)
        return super().write(vals)

    # item 4: validations
    # ---- guardrails ------------------------------------------------------
    @api.constrains("pan")
    def _check_pan_format(self):
        for rec in self:
            if rec.pan and not re.fullmatch(r"[A-Z]{5}[0-9]{4}[A-Z]", rec.pan.strip().upper()):
                raise ValidationError(_("PAN must look like ABCDE1234F."))

    @api.constrains("gst_number")
    def _check_gst_format(self):
        for rec in self:
            gst = (rec.gst_number or "").strip().upper()
            if gst and not re.fullmatch(r"[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][0-9A-Z]Z[0-9A-Z]", gst):
                raise ValidationError(_("GST No. must be a valid GSTIN (e.g. 27ABCDE1234F1Z5)."))

    @api.constrains("ifsc_code")
    def _check_ifsc_format(self):
        for rec in self:
            if rec.ifsc_code and not re.fullmatch(r"[A-Z]{4}0[A-Z0-9]{6}", rec.ifsc_code.strip().upper()):
                raise ValidationError(_("IFSC must look like SBIN0001234."))

    @api.constrains("account_holder", "bank_name")
    def _check_alpha_names(self):
        for rec in self:
            for fname, label in (("account_holder", "Account Holder Name"),
                                 ("bank_name", "Bank Name")):
                val = rec[fname] or ""
                if val and not re.fullmatch(r"[A-Za-z ]+", val):
                    raise ValidationError(_("%s may contain letters and spaces only.") % label)

    @api.constrains("account_no")
    def _check_account_no(self):
        for rec in self:
            if rec.account_no and not re.fullmatch(r"[0-9]+", rec.account_no):
                raise ValidationError(_("Account Number may contain digits only."))

    def _compute_s3_attachment_count(self):
        for rec in self:
            rec.s3_attachment_count = self.env["rent.s3.attachment"].search_count([
                ("res_model", "=", "rent.owner"), ("res_id", "=", rec.id)])

    def action_open_attachments(self):
        self.ensure_one()
        return {"type": "ir.actions.act_window", "name": "Documents (S3)",
                "res_model": "rent.s3.attachment", "view_mode": "tree,form",
                "domain": [("res_model", "=", "rent.owner"), ("res_id", "=", self.id)],
                "context": {"default_res_model": "rent.owner", "default_res_id": self.id}}

    def _get_approval_details(self):
        self.ensure_one()
        return "Owner: %s | State: %s" % (self.name or "-", self.state_id.name or "-")