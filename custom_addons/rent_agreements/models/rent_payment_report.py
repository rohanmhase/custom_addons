# -*- coding: utf-8 -*-
import base64
import io

from odoo import api, fields, models, _
from odoo.exceptions import UserError, ValidationError


class RentPaymentReportWizard(models.TransientModel):
    _name = "rent.payment.report.wizard"
    _description = "Payment Report Download Wizard"

    date_from = fields.Date("From", required=True,
                            default=lambda self: fields.Date.context_today(self).replace(day=1))
    date_to = fields.Date("To", required=True,
                          default=lambda self: fields.Date.context_today(self))

    @api.constrains("date_from", "date_to")
    def _check_range(self):
        for w in self:
            if w.date_from and w.date_to and w.date_to < w.date_from:
                raise ValidationError(_("To date must be after the From date."))

    def action_download(self):
        """Read-only XLSX of exactly the rows shown on the Payment Report
        page (rent month overlapping the range). Nothing is uploaded."""
        self.ensure_one()
        rows = self.env["rent.payment"].sudo().search([
            ("month_from", "<=", self.date_to),
            ("month_to", ">=", self.date_from),
            "|", "|", "|",
            ("monthly_sheet_id", "=", False),
            ("monthly_sheet_id.state", "=", "confirmed"),
            ("monthly_sheet_id.on_hold", "=", True),
            ("amount_paid", "!=", 0),
            ("agreement_id.active", "=", True),
        ], order="agreement_id, owner_id, month_from")
        if not rows:
            raise UserError(_(
                "No payment rows found for %s to %s.",
                self.date_from.strftime("%m-%d-%Y"),
                self.date_to.strftime("%m-%d-%Y")))
        try:
            import openpyxl
            from openpyxl.styles import PatternFill, Font, Alignment
        except ImportError:
            raise UserError(_("Python package 'openpyxl' is not installed. Run: pip install openpyxl"))
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Payment Report"
        headers = [
            "Payment", "Rent No.", "Location", "Owner", "From", "To", "Due Date",
            "Arrear", "Rent", "Rent GST", "Maintenance", "Maint GST", "Rent TDS",
            "Maint TDS", "Deduction (Refundable)", "Deduction (Non-Refundable)",
            "Payable", "Actual Payable", "Remaining", "Amount Paid", "Paid On",
            "UTR", "Mode", "Remarks", "Status",
        ]
        green = PatternFill("solid", fgColor="C6EFCE")
        for col, h in enumerate(headers, 1):
            c = ws.cell(row=1, column=col, value=h)
            c.fill = green
            c.font = Font(bold=True)
            c.alignment = Alignment(horizontal="center")

        def _d(val):
            return val.strftime("%m-%d-%Y") if val else ""

        money_cols = range(8, 21)  # Arrear .. Amount Paid
        totals = {c: 0.0 for c in money_cols}
        row = 2
        for r in rows:
            vals = [
                r.name or "",
                r.agreement_id.name or "",
                r.location_id.name or "",
                r.owner_name or r.owner_id.owner_id.name or "",
                _d(r.month_from), _d(r.month_to), _d(r.date_due),
                r.arrear, r.rent, r.rent_gst, r.maintenance, r.maintenance_gst,
                r.rent_tds, r.maintenance_tds,
                r.deduct_refundable, r.deduct_non_refundable,
                r.payable_amount, r.actual_payable_amount, r.remaining_amount,
                r.amount_paid,
                _d(r.date_paid), r.utr or "",
                r.get_payment_mode_display() or "",
                r.notes or "",
                r.get_status_display() or "",
            ]
            for col, v in enumerate(vals, 1):
                ws.cell(row=row, column=col, value=v)
                if col in totals:
                    totals[col] += v or 0.0
            row += 1
        ws.cell(row=row, column=1, value="Total").font = Font(bold=True)
        for col in money_cols:
            ws.cell(row=row, column=col,
                    value=round(totals[col], 2)).font = Font(bold=True)
        buf = io.BytesIO()
        wb.save(buf)
        out = base64.b64encode(buf.getvalue())
        fname = "payment_report_%s.xlsx" % fields.Date.context_today(self).strftime("%m-%d-%Y")
        att = self.env["ir.attachment"].sudo().create({
            "name": fname, "type": "binary", "datas": out,
            "res_model": "rent.payment.report.wizard", "res_id": self.id,
        })
        return {"type": "ir.actions.act_url",
                "url": "/web/content/%s?download=true" % att.id,
                "target": "self"}


class RentPayment(models.Model):
    _inherit = "rent.payment"

    def action_open_payment_report(self):
        """Popup for the From/To range, then download (list header button)."""
        return {
            "type": "ir.actions.act_window",
            "name": "Download Payment Report",
            "res_model": "rent.payment.report.wizard",
            "view_mode": "form",
            "target": "new",
        }