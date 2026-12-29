# -*- coding: utf-8 -*-
import base64
import io
from datetime import datetime

from odoo import api, fields, models, _
from odoo.exceptions import UserError


class RentPaymentImport(models.TransientModel):
    _name = "rent.payment.import"
    _description = "Mark as Paid — Import Payment Sheet"

    file = fields.Binary(string="Payment Sheet (XLSX)", required=True)
    file_name = fields.Char()

    def action_import(self):
        """Item 6: read the sheet the user filled (Amount Paid + UTR) and
        create/lock payment-log rows. Downloading the sheet creates NOTHING;
        only this import records payments."""
        self.ensure_one()
        if not self.env.user.has_group("rent_agreements.group_rent_agreements_moderator"):
            raise UserError(_("Only a Moderator or Administrator can import payments."))
        try:
            import openpyxl
        except ImportError:
            raise UserError(_("Python package 'openpyxl' is not installed. Run: pip install openpyxl"))
        try:
            wb = openpyxl.load_workbook(
                io.BytesIO(base64.b64decode(self.file)), data_only=True)
        except Exception:
            raise UserError(_("This file could not be opened as an Excel (.xlsx) sheet."))
        ws = wb.active
        header = []
        for first in ws.iter_rows(min_row=1, max_row=1, values_only=True):
            header = [str(h).strip().lower() if h is not None else "" for h in first]
        if "rent no." not in header:
            raise UserError(_(
                "This is not a Monthly Payment Sheet — the column 'Rent No.' "
                "is missing."))

        Payment = self.env["rent.payment"]
        rows = 0
        for r in ws.iter_rows(min_row=2, values_only=True):
            if not r or not r[0] or str(r[0]).strip().lower() in (
                    "rent no.", "total", "grand total"):
                continue
            vals = self._row_vals(r, header)
            if not vals:
                continue
            existing = Payment.search([
                ("agreement_id", "=", vals["agreement_id"]),
                ("owner_id", "=", vals["owner_id"]),
                ("month_from", "<=", vals["month_to"]),
                ("month_to", ">=", vals["month_from"]),
            ], limit=1)
            # Hold: a month sheet flagged On Hold is NOT locked by this import
            sheet = self.env["rent.monthly.sheet"].sudo().search([
                ("agreement_id", "=", vals["agreement_id"]),
                ("date_from", "<=", vals["month_to"]),
                ("date_to", ">=", vals["month_from"]),
            ], limit=1)
            hold = bool(sheet and sheet.on_hold)
            if existing:
                if existing.amount_paid and not vals.get("amount_paid"):
                    # blank / 0 in the sheet must never wipe money already recorded
                    rows += 1
                    continue
                upd = {"amount_paid": vals.get("amount_paid", 0.0),
                       "utr": vals.get("utr")}
                if not hold:
                    upd["locked"] = True
                existing.write(upd)
            else:
                vals["locked"] = not hold
                Payment.create(vals)
            rows += 1
        if not rows:
            raise UserError(_("No valid rows found in the sheet."))
        return {"type": "ir.actions.act_window", "name": "Payment Log",
                "res_model": "rent.payment", "view_mode": "tree,form",
                "domain": [("locked", "=", True)], "target": "current"}

    def _row_vals(self, r, header):
        def g(*names):
            for n in names:
                n = str(n).strip().lower()
                if n in header:
                    i = header.index(n)
                    if i < len(r):
                        return r[i]
            return None

        def d(v):
            if not v:
                return False
            if isinstance(v, datetime):
                return v.date()
            if hasattr(v, "date") and not isinstance(v, str):
                try:
                    return v.date()
                except Exception:
                    pass
            s = str(v).strip()[:10]
            for fmt in ("%m-%d-%Y", "%Y-%m-%d"):
                try:
                    return datetime.strptime(s, fmt).date()
                except ValueError:
                    continue
            raise UserError(_("Cannot read date '%s'. Please use MM-DD-YYYY.") % v)

        def m(v):
            if v in (None, ""):
                return 0.0
            try:
                return float(str(v).replace(",", "").strip() or 0.0)
            except ValueError:
                raise UserError(_("Cannot read the amount '%s' in the sheet.") % v)

        rent_no = g("rent no.")
        ag = self.env["rent.agreement"].search([("name", "=", rent_no)], limit=1)
        if not ag:
            return {}
        owner_name = str(g("owner", "owner name") or "").strip()
        ol = ag.owner_ids.filtered(
            lambda o: (o.owner_id.name or "").strip().lower() == owner_name.lower())[:1]
        if not ol:
            raise UserError(_(
                "Owner '%s' was not found on agreement %s. The Owner column in "
                "the sheet must match the owner name in the Owners tab.")
                % (owner_name or "—", ag.name or "—"))
        month_from = d(g("from"))
        month_to = d(g("to"))
        if not (month_from and month_to):
            raise UserError(_(
                "Rent No. %s — Owner %s: the From / To dates are empty or unreadable.")
                % (ag.name, owner_name))
        return {
            "agreement_id": ag.id,
            "owner_id": ol.id,
            "month_from": month_from,
            "month_to": month_to,
            "arrear": m(g("arrear")),
            "rent": m(g("rent")),
            "rent_gst": m(g("rent gst")),
            "maintenance": m(g("maintenance")),
            "maintenance_gst": m(g("maint gst", "maintenance gst")),
            "rent_tds": m(g("rent tds")),
            "maintenance_tds": m(g("maint tds", "maintenance tds")),
            "deduct_refundable": m(g("deduction (refundable)", "deduct refundable")),
            "deduct_non_refundable": m(g("deduction (non-refundable)", "deduct non refundable")),
            "notes": g("remarks", "notes") or "",
            "amount_paid": m(g("amount paid")),
            "utr": g("utr") or "",
        }