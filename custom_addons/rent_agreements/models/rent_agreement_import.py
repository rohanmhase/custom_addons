# -*- coding: utf-8 -*-
import base64
import io
import re
from datetime import date, datetime

from odoo import api, fields, models, SUPERUSER_ID, _
from odoo.exceptions import UserError

try:
    import openpyxl
    from openpyxl.styles import PatternFill, Font, Alignment
    from openpyxl.utils.datetime import from_excel
except ImportError:
    openpyxl = None

HEADERS = [
    "Rent No.", "Location", "Start Date", "End Date", "Due Day",
    "Deposit Amount", "Notes", "Owner Name", "PAN No", "GST No",
    "GST Effective From", "State", "Account Holder Name", "Account Number",
    "IFSC Code", "Bank Name", "Owner From", "Owner To", "Split Type",
    "Fixed Amount", "Percent", "Maintenance Amount", "Rent GST %",
    "Rent TDS %", "Maint TDS %", "Period From", "Period To",
    "Total Monthly Rent", "Period 2 From", "Period 2 To", "Period 2 Rent",
    "Period 3 From", "Period 3 To", "Period 3 Rent",
    "Period 4 From", "Period 4 To", "Period 4 Rent",
    "Period 5 From", "Period 5 To", "Period 5 Rent", "Note",
]
PERIOD_IDX = [(25, 26, 27), (28, 29, 30), (31, 32, 33), (34, 35, 36), (37, 38, 39)]
# (owner field, column index) — written to the owner record when filled
OWNER_CELLS = [
    ("pan", 8), ("gst_number", 9), ("account_holder", 12),
    ("account_no", 13), ("ifsc_code", 14), ("bank_name", 15),
]
SPLIT_MAP = {"fixed": "fixed", "fixed amount": "fixed", "amount": "fixed",
             "percent": "percent", "%": "percent", "percentage": "percent",
             "share": "percent", "% of period total": "percent"}
STATE_MAP = {"draft": "draft", "running": "running", "active": "running",
             "expired": "expired", "terminated": "terminated"}


class RentAgreementImport(models.TransientModel):
    _name = "rent.agreement.import"
    _description = "Agreement Import (Excel)"

    file = fields.Binary(string="Agreement Excel (XLSX)")
    file_name = fields.Char()
    auto_approve = fields.Boolean(
        string="Approve after import", default=True,
        help="Mark the imported agreements Approved immediately. Only an "
             "approver (Configuration > Approvers) or a Rent Agreements "
             "manager can use this.")

    # ---- helpers --------------------------------------------------------
    def _check_openpyxl(self):
        if openpyxl is None:
            raise UserError(_("Python package 'openpyxl' is not installed. Run: pip install openpyxl"))

    def _importer_can_approve(self):
        user = self.env.user
        if user.id == SUPERUSER_ID:
            return True
        return user.has_group("rent_agreements.group_rent_agreements_manager")

    @staticmethod
    def _parse_date(v):
        if v in (None, ""):
            return False
        if isinstance(v, datetime):
            return v.date()
        if isinstance(v, date):
            return v
        if isinstance(v, (int, float)):
            return from_excel(v).date()
        s = str(v).strip()
        m = re.match(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})$", s)
        if m:
            a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
            if a > 12 >= b:
                return date(y, b, a)  # DD/MM/YYYY
            if b > 12 >= a:
                return date(y, a, b)  # MM/DD/YYYY
            return date(y, a, b)  # both small: MM/DD/YYYY (Odoo native)
        m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})$", s)
        if m:
            return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        raise ValueError(s)

    @staticmethod
    def _num(v):
        if v in (None, ""):
            return None
        if isinstance(v, (int, float)):
            return float(v)
        s = str(v).strip().replace(",", "").replace("₹", "").replace("%", "")
        return float(s)

    @staticmethod
    def _cell(r, i):
        return r[i] if i < len(r) else None

    # ---- template (empty structure, 5 period groups) ---------------------
    def action_download_template(self):
        self._check_openpyxl()
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Import"
        green = PatternFill("solid", fgColor="C6EFCE")
        for col, h in enumerate(HEADERS, 1):
            c = ws.cell(row=1, column=col, value=h)
            c.fill = green
            c.font = Font(bold=True)
            c.alignment = Alignment(horizontal="center")
        buf = io.BytesIO()
        wb.save(buf)
        out = base64.b64encode(buf.getvalue())
        att = self.env["ir.attachment"].sudo().create({
            "name": "agreement_import_structure.xlsx", "type": "binary",
            "datas": out, "res_model": "rent.agreement.import", "res_id": self.id,
        })
        return {"type": "ir.actions.act_url",
                "url": "/web/content/%s?download=true" % att.id,
                "target": "self"}

    # ---- import ---------------------------------------------------------
    def action_import(self):
        self.ensure_one()
        if not self.file:
            raise UserError(_("Attach the Agreement Excel (XLSX) file first."))
        if self.auto_approve and not self._importer_can_approve():
            raise UserError(_(
                "Only a Rent Agreements manager (Administrator) can use "
                "'Approve after import'. Uncheck it or ask your administrator "
                "to run the import."))
        groups = self._group_rows()
        errors, ags, ols, pls = self._validate(groups)
        if errors:
            raise UserError(_("Fix these and re-import:\n- %s",
                              "\n- ".join(errors[:15])))
        OwnerLine = self.env["rent.owner.line"].with_context(rent_approval_skip=True)
        PeriodLine = self.env["rent.period.line"].with_context(rent_approval_skip=True)
        cache = {}
        created = self.env["rent.agreement"]
        for a in ags:
            ag = self.env["rent.agreement"].create({
                "name": a["name"], "location_id": a["location_id"],
                "date_start": a["date_start"], "date_end": a["date_end"],
                "due_day": a["due_day"], "deposit_amount": a["deposit"],
                "state": a["state"], "note": a["note"] or False,
            })
            created |= ag
            for o in ols.get(a["name"], []):
                owner = self._match_or_create_owner(o, cache)
                vals = {
                    "agreement_id": ag.id, "owner_id": owner.id,
                    "split_type": o["split_type"],
                    "fixed_amount": o["fixed"] or 0.0,
                    "percent": o["percent"] or 0.0,
                    "maintenance_amount": o["maint"] or 0.0,
                    "rent_gst_pct": o["gst_pct"] or 0.0,
                    "rent_tds_pct": o["tds_pct"] or 0.0,
                    "maintenance_tds_pct": o["m_tds_pct"] or 0.0,
                }
                if "date_from" in self.env["rent.owner.line"]._fields:
                    vals["date_from"] = o["from"]
                if "date_to" in self.env["rent.owner.line"]._fields:
                    vals["date_to"] = o["to"]
                OwnerLine.create(vals)
            for p in pls.get(a["name"], []):
                PeriodLine.create({
                    "agreement_id": ag.id, "date_from": p["from"],
                    "date_to": p["to"], "monthly_rent": p["rent"],
                    "note": p["note"] or False,
                })
        if self.auto_approve:
            created.action_approve()
        return {"type": "ir.actions.act_window",
                "name": "Imported Agreements",
                "res_model": "rent.agreement", "view_mode": "tree,form",
                "domain": [("id", "in", created.ids)], "target": "current"}

    def _match_or_create_owner(self, o, cache):
        Owner = self.env["rent.owner"]
        name = o["owner_name"]
        key = name.lower()
        if key in cache:
            owner = cache[key]
        else:
            owner = Owner.search([("name", "ilike", name)], limit=50).filtered(
                lambda x: (x.name or "").strip().lower() == key)[:1]
            if not owner and o["pan"]:
                owner = Owner.search([("pan", "=", o["pan"])], limit=1)
            if not owner:
                owner = Owner.create({"name": name})
            cache[key] = owner
        # fill owner master data from the row (only when filled and different)
        upd = {}
        for fname, idx in OWNER_CELLS:
            val = o["cells"].get(idx)
            if val and owner[fname] != val:
                upd[fname] = val
        if o["gst_from"] and owner.gst_effective_from != o["gst_from"]:
            upd["gst_effective_from"] = o["gst_from"]
        if upd:
            owner.write(upd)
        return owner

    # ---- parse ----------------------------------------------------------
    def _group_rows(self):
        self._check_openpyxl()
        try:
            wb = openpyxl.load_workbook(
                io.BytesIO(base64.b64decode(self.file)), data_only=True)
        except Exception:
            raise UserError(_("Could not read the file. Download the empty structure and fill it."))
        ws = wb.active
        expected = [h.lower() for h in HEADERS]
        got = [str(c.value).strip().lower() if c.value is not None else ""
               for c in ws[1]]
        if got[:len(expected)] != expected:
            raise UserError(_(
                "Header row must be exactly (row 1): %s. Use the Download "
                "Empty Structure button.", " | ".join(HEADERS)))
        groups, order = {}, []
        for n, r in enumerate(ws.iter_rows(min_row=2, values_only=True), start=2):
            if not r or all(v in (None, "") for v in r):
                continue
            name = str(r[0] or "").strip()
            if not name:
                raise UserError(_("Row %s: Rent No. is required.", n))
            if name not in groups:
                groups[name] = []
                order.append(name)
            groups[name].append((n, r))
        if not order:
            raise UserError(_("No data rows found in the sheet."))
        return [(name, groups[name]) for name in order]

    def _validate(self, groups):
        errors, ags, ols, pls = [], [], {}, {}

        for name, rows in groups:
            first_n, first = rows[0]

            # ---- agreement cells (first row wins)
            if self.env["rent.agreement"].search_count([("name", "=", name)]):
                errors.append("Row %s: agreement '%s' already exists in the system." % (first_n, name))
                continue
            loc = str(self._cell(first, 1) or "").strip()
            try:
                start = self._parse_date(self._cell(first, 2))
                end = self._parse_date(self._cell(first, 3))
            except ValueError as e:
                errors.append("Row %s (%s): bad date (%s). Use Excel dates or MM/DD/YYYY." % (first_n, name, e))
                continue
            if not (start and end):
                errors.append("Row %s (%s): Start Date and End Date are required." % (first_n, name))
                continue
            if end < start:
                errors.append("Row %s (%s): End Date is before Start Date." % (first_n, name))
                continue
            location = self.env["rent.location"].search([("name", "ilike", loc)], limit=50).filtered(
                lambda x: (x.name or "").strip().lower() == loc.lower())[:1]
            if not location:
                errors.append(
                    "Row %s (%s): Location '%s' not found (names come from the location sync)." % (first_n, name, loc))
                continue
            due_day = 5
            if self._cell(first, 4) not in (None, ""):
                try:
                    due_day = int(self._num(self._cell(first, 4)))
                except (TypeError, ValueError):
                    errors.append("Row %s (%s): Due Day must be a number (1-31)." % (first_n, name))
                    continue
                if not (1 <= due_day <= 31):
                    errors.append("Row %s (%s): Due Day must be between 1 and 31." % (first_n, name))
                    continue
            try:
                deposit = self._num(self._cell(first, 5)) or 0.0
            except (TypeError, ValueError):
                errors.append("Row %s (%s): Deposit Amount must be a number." % (first_n, name))
                continue
            state = str(self._cell(first, 11) or "draft").strip().lower()
            if state not in STATE_MAP:
                errors.append("Row %s (%s): State '%s' must be draft/running/expired/terminated." % (first_n, name,
                                                                                                     self._cell(first,
                                                                                                                11)))
                continue

            # ---- periods (all rows, duplicates ignored; extra owner-less
            #      rows allow more than 5 periods)
            periods, seen_p = [], set()
            note = ""
            for n, r in rows:
                if not note:
                    note = str(self._cell(r, 40) or "").strip()
                for fi, ti, ri in PERIOD_IDX:
                    if all(self._cell(r, i) in (None, "") for i in (fi, ti, ri)):
                        continue
                    try:
                        p_from = self._parse_date(self._cell(r, fi))
                        p_to = self._parse_date(self._cell(r, ti))
                        rent = self._num(self._cell(r, ri))
                    except (TypeError, ValueError) as e:
                        errors.append("Row %s (%s): bad period date/rent (%s)." % (n, name, e))
                        continue
                    if not (p_from and p_to):
                        errors.append("Row %s (%s): every filled period needs From and To." % (n, name))
                        continue
                    if p_to < p_from:
                        errors.append("Row %s (%s): period To is before From." % (n, name))
                        continue
                    if rent is None or rent < 0:
                        errors.append("Row %s (%s): every filled period needs Total Monthly Rent (>= 0)." % (n, name))
                        continue
                    key = (p_from, p_to, rent)
                    if key in seen_p:
                        continue
                    seen_p.add(key)
                    periods.append({"from": p_from, "to": p_to, "rent": rent, "note": ""})
            periods.sort(key=lambda p: p["from"])
            for i, p in enumerate(periods):
                for q in periods[i + 1:]:
                    if q["from"] <= p["to"]:
                        errors.append("Row %s (%s): periods %s→%s and %s→%s overlap."
                                      % (first_n, name, p["from"], p["to"], q["from"], q["to"]))
            if periods:
                periods[-1]["note"] = note

            # ---- owners (every row with an Owner Name)
            owners, seen_o = [], set()
            for n, r in rows:
                owner_name = str(self._cell(r, 7) or "").strip()
                if not owner_name:
                    continue  # owner-less row = extra periods only
                if owner_name.lower() in seen_o:
                    errors.append("Row %s (%s): owner '%s' appears twice." % (n, name, owner_name))
                    continue
                seen_o.add(owner_name.lower())
                split = str(self._cell(r, 18) or "").strip().lower()
                if split not in SPLIT_MAP:
                    errors.append(
                        "Row %s (%s): Split Type '%s' must be fixed or percent." % (n, name, self._cell(r, 18)))
                    continue
                try:
                    o_from = self._parse_date(self._cell(r, 16))
                    o_to = self._parse_date(self._cell(r, 17))
                    fixed = self._num(self._cell(r, 19)) or 0.0
                    percent = self._num(self._cell(r, 20)) or 0.0
                    maint = self._num(self._cell(r, 21)) or 0.0
                    gst_pct = self._num(self._cell(r, 22)) or 0.0
                    tds_pct = self._num(self._cell(r, 23)) or 0.0
                    m_tds_pct = self._num(self._cell(r, 24)) or 0.0
                    gst_from = self._parse_date(self._cell(r, 10))
                except (TypeError, ValueError) as e:
                    errors.append("Row %s (%s): bad owner number/date (%s)." % (n, name, e))
                    continue
                if o_from and o_to and o_to < o_from:
                    errors.append("Row %s (%s): Owner To is before Owner From." % (n, name))
                    continue
                if SPLIT_MAP[split] == "percent" and not (0 <= percent <= 100):
                    errors.append("Row %s (%s): Percent must be between 0 and 100." % (n, name))
                    continue
                cells = {}
                for fname, idx in OWNER_CELLS:
                    if fname == "pan":
                        val = str(self._cell(r, idx) or "").strip()
                    else:
                        val = str(self._cell(r, idx) or "").strip()
                    cells[idx] = val or None
                owners.append({
                    "owner_name": owner_name, "split_type": SPLIT_MAP[split],
                    "fixed": fixed, "percent": percent, "maint": maint,
                    "gst_pct": gst_pct, "tds_pct": tds_pct, "m_tds_pct": m_tds_pct,
                    "from": o_from, "to": o_to, "gst_from": gst_from,
                    "pan": cells.get(8) or "", "cells": cells,
                })

            if not owners:
                errors.append("Agreement '%s': no owner rows (every owner needs a row with its Owner Name)." % name)
            if not periods:
                errors.append("Agreement '%s': no rent periods filled." % name)
            if errors and (not owners or not periods):
                continue
            ags.append({"name": name, "location_id": location.id,
                        "date_start": start, "date_end": end, "due_day": due_day,
                        "deposit": deposit, "state": STATE_MAP[state],
                        "note": str(self._cell(first, 6) or "").strip()})
            ols[name] = owners
            pls[name] = periods
        return errors, ags, ols, pls


class RentAgreement(models.Model):
    _inherit = "rent.agreement"

    def action_open_agreement_import(self):
        return {"type": "ir.actions.act_window",
                "name": "Import Agreements",
                "res_model": "rent.agreement.import",
                "view_mode": "form", "target": "new"}
