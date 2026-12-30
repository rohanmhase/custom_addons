# -*- coding: utf-8 -*-
import base64
import calendar
import io
from datetime import date

from odoo import api, fields, models, _
from odoo.exceptions import UserError

_MONTH_SEL = [(str(i), name) for i, name in enumerate(calendar.month_name) if i]


class RentPaymentSheetWizard(models.TransientModel):
    _name = "rent.payment.sheet.wizard"
    _description = "Monthly Rent Payment Sheet Wizard"

    month = fields.Selection(_MONTH_SEL, string="Month", required=True,
                             default=lambda self: str(fields.Date.context_today(self).month))
    year = fields.Selection("_selection_year", string="Year", required=True,
                            default=lambda self: str(fields.Date.context_today(self).year))
    date_from = fields.Date("From", compute="_compute_window")
    date_to = fields.Date("To", compute="_compute_window")
    line_ids = fields.One2many("rent.payment.sheet.line", "wizard_id",
                               string="Payment Lines", readonly=True)
    has_pending = fields.Boolean("Pending Work", readonly=True)
    pending_note = fields.Char("Pending Note", readonly=True)

    @api.model
    def _selection_year(self):
        """Built on every page load: a hard-coded list goes stale in January."""
        this_year = fields.Date.context_today(self).year
        return [(str(y), str(y)) for y in range(this_year - 2, this_year + 8)]

    @api.depends("month", "year")
    def _compute_window(self):
        for w in self:
            w.date_from, w.date_to = w._window()

    def _window(self):
        """(first day, last day) of the selected month; (False, False) if not set."""
        self.ensure_one()
        if not self.month or not self.year:
            return (False, False)
        month, year = int(self.month), int(self.year)
        return (date(year, month, 1),
                date(year, month, calendar.monthrange(year, month)[1]))

    def _pending_agreements(self):
        """Agreements whose work for the selected month is still pending
        (opened but neither confirmed nor on hold)."""
        self.ensure_one()
        date_from, date_to = self._window()
        if not date_from:
            return self.env["rent.monthly.sheet"].browse()
        sheets = self.env["rent.monthly.sheet"].sudo().search([
            ("date_from", ">=", date_from),
            ("date_from", "<=", date_to),
            ("state", "!=", "confirmed"),
            ("on_hold", "!=", True),
            ("agreement_id.active", "=", True),
        ])
        return sheets.mapped("agreement_id")

    def _fetch_line_commands(self):
        """Pull the rows saved in the Payments tab for the selected month.
        Nothing is computed here — values come as they were saved."""
        self.ensure_one()
        date_from, date_to = self._window()
        if not date_from:
            return []
        rows = self.env["rent.payment"].sudo().search([
            ("month_from", "<=", date_to),
            ("month_to", ">=", date_from),
            '|', '|', ('monthly_sheet_id', '=', False),
            ('monthly_sheet_id.state', '=', 'confirmed'), ('amount_paid', '!=', 0),
            ('agreement_id.active', '=', True)],
            order="agreement_id, owner_id, month_from")

        return [(0, 0, {
            "agreement_id": r.agreement_id.id,
            "owner_line_id": r.owner_id.id,
            "date_from": r.month_from,
            "date_to": r.month_to,
            "arrear": r.arrear,
            "rent": r.rent,
            "rent_gst": r.rent_gst,
            "maintenance": r.maintenance,
            "maintenance_gst": r.maintenance_gst,
            "rent_tds": r.rent_tds,
            "maintenance_tds": r.maintenance_tds,
            "deduct_refundable": r.deduct_refundable,
            "deduct_non_refundable": r.deduct_non_refundable,
            "payable_amount": r.payable_amount,
            "actual_payable_amount": r.actual_payable_amount,
            "remaining_amount": r.remaining_amount,
            "amount_paid": r.amount_paid,
            "utr": r.utr,
            "notes": r.notes,
        }) for r in rows]

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if "line_ids" in fields_list:
            wizard = self.new({k: res[k] for k in ("month", "year") if k in res})
            res["line_ids"] = wizard._fetch_line_commands()
            pending = wizard._pending_agreements()
            res["has_pending"] = bool(pending)
            res["pending_note"] = (_(
                "Work still pending (not confirmed / not on hold): %s",
                ", ".join(pending.mapped("name"))) if pending else False)
        return res

    @api.onchange("month", "year")
    def _onchange_period(self):
        self.line_ids = [(5, 0, 0)] + self._fetch_line_commands()
        pending = self._pending_agreements()
        self.has_pending = bool(pending)
        self.pending_note = (_(
            "Work still pending (not confirmed / not on hold): %s",
            ", ".join(pending.mapped("name"))) if pending else False)

    def action_export(self):
        """Download the monthly payment sheet (XLSX) of the fetched rows."""
        self.ensure_one()
        if not (self.month and self.year):
            raise UserError(_("Select the Month and the Year first."))
        # Always rebuild from the Payments tab for the selected month: the
        # onchange only fills lines in the browser and `line_ids` is readonly,
        # so the saved record can hold a stale (or empty) list.
        self.line_ids = [(5, 0, 0)] + self._fetch_line_commands()
        if not self.line_ids:
            raise UserError(_(
                "No payment rows found for %s/%s in the Payments tab.",
                self.month, self.year))
        return self.env["rent.payment.sheet.line"].action_export_sheet(self)


class RentPaymentSheetLine(models.TransientModel):
    _name = "rent.payment.sheet.line"
    _description = "Monthly Rent Payment Sheet — Line"

    wizard_id = fields.Many2one("rent.payment.sheet.wizard", required=True,
                                ondelete="cascade")
    agreement_id = fields.Many2one("rent.agreement", "Rent No.", required=True)
    owner_line_id = fields.Many2one("rent.owner.line", "Owner", required=True)
    location_id = fields.Many2one(related="agreement_id.location_id")
    date_from = fields.Date("From")
    date_to = fields.Date("To")

    # amounts pulled from the rent.payment row (nothing computed or editable)
    arrear = fields.Monetary("Arrear", currency_field="currency_id")
    rent = fields.Monetary("Rent", currency_field="currency_id")
    rent_gst = fields.Monetary("Rent GST", currency_field="currency_id")
    maintenance = fields.Monetary("Maintenance", currency_field="currency_id")
    maintenance_gst = fields.Monetary("Maintenance GST", currency_field="currency_id")
    rent_tds = fields.Monetary("Rent TDS", currency_field="currency_id")
    maintenance_tds = fields.Monetary("Maintenance TDS", currency_field="currency_id")
    deduct_refundable = fields.Monetary("Deduction (Refundable)",
                                        currency_field="currency_id")
    deduct_non_refundable = fields.Monetary("Deduction (Non-Refundable)",
                                            currency_field="currency_id")
    payable_amount = fields.Monetary("Payable Amount", currency_field="currency_id")
    actual_payable_amount = fields.Monetary("Actual Payable Amount",
                                            currency_field="currency_id")
    remaining_amount = fields.Monetary("Remaining Amount", currency_field="currency_id")
    amount_paid = fields.Monetary("Amount Paid", currency_field="currency_id")
    utr = fields.Char("UTR / Cheque No.")
    notes = fields.Char("Remarks")
    currency_id = fields.Many2one(related="agreement_id.currency_id")

    # owner banking, pulled from the Owners section
    account_holder = fields.Char(related="owner_line_id.owner_id.account_holder")
    account_no = fields.Char(related="owner_line_id.owner_id.account_no")
    ifsc_code = fields.Char(related="owner_line_id.owner_id.ifsc_code")
    bank_name = fields.Char(related="owner_line_id.owner_id.bank_name")

    # ---- Download payment report (XLSX) — format unchanged -------------
    @api.model
    def action_export_sheet(self, wizard):
        """24 columns, MM-DD-YYYY dates, light-green headers, 1 blank line
        between agreement groups. Values are pulled from the saved rows."""
        try:
            import openpyxl
            from openpyxl.styles import PatternFill, Font, Alignment
        except ImportError:
            raise UserError(_("Python package 'openpyxl' is not installed. Run: pip install openpyxl"))
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Payment Sheet"
        headers = [
            "Rent No.", "Location", "Owner", "Acct Holder", "Acct No", "IFSC",
            "Bank", "From", "To", "Arrear", "Rent", "Rent GST", "Maintenance",
            "Maint GST", "Rent TDS", "Maint TDS", "Deduction (Refundable)",
            "Deduction (Non-Refundable)", "Payable", "Actual Payable",
            "Remaining", "Remarks", "Amount Paid", "UTR",
        ]
        green = PatternFill("solid", fgColor="C6EFCE")
        for col, h in enumerate(headers, 1):
            c = ws.cell(row=1, column=col, value=h)
            c.fill = green
            c.font = Font(bold=True)
            c.alignment = Alignment(horizontal="center")
        lines = wizard.line_ids.sorted(
            lambda l: (l.agreement_id.name or "", l.owner_line_id.owner_id.name or ""))
        groups = []
        for l in lines:
            if not groups or groups[-1][0] != l.agreement_id:
                groups.append((l.agreement_id, []))
            groups[-1][1].append(l)
        row = 2
        for _ag, glines in groups:
            for l in glines:
                vals = [
                    l.agreement_id.name or "",
                    l.location_id.name or "",
                    l.owner_line_id.owner_id.name or "",
                    l.account_holder or "", l.account_no or "",
                    l.ifsc_code or "", l.bank_name or "",
                    l.date_from.strftime("%m-%d-%Y") if l.date_from else "",
                    l.date_to.strftime("%m-%d-%Y") if l.date_to else "",
                    l.arrear, l.rent, l.rent_gst, l.maintenance, l.maintenance_gst,
                    l.rent_tds, l.maintenance_tds,
                    l.deduct_refundable, l.deduct_non_refundable,
                    l.payable_amount, l.actual_payable_amount, l.remaining_amount,
                    l.notes or "", l.amount_paid, l.utr or "",
                ]
                for col, v in enumerate(vals, 1):
                    ws.cell(row=row, column=col, value=v)
                row += 1
            row += 1  # one blank line between agreement groups
        buf = io.BytesIO()
        wb.save(buf)
        out = base64.b64encode(buf.getvalue())
        fname = "payment_report_%s.xlsx" % date.today().strftime("%m-%d-%Y")
        att = self.env["ir.attachment"].sudo().create({
            "name": fname, "type": "binary", "datas": out,
            "res_model": "rent.payment.sheet.wizard", "res_id": wizard.id,
        })
        return {"type": "ir.actions.act_url",
                "url": "/web/content/%s?download=true" % att.id,
                "target": "self"}
