import json
import logging
import urllib.request
import urllib.error
from datetime import datetime, timedelta
from odoo import models, fields, api
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class ClinicMetabaseConfig(models.Model):
    _name = "clinic.metabase.config"
    _description = "Clinic Metabase Connector"

    name = fields.Char(string="Connection Name", default="Clinic Performance Feed", required=True)
    auth_mode = fields.Selection([
        ("api_key", "Metabase API (Base URL + API Key + Question ID)"),
        ("public_url", "Public JSON URL"),
    ], string="Connection Type", default="api_key", required=True)
    base_url = fields.Char(string="Metabase Base URL", placeholder="https://metabase.yourdomain.com")
    api_key = fields.Char(string="Metabase API Key (x-api-key)")
    card_id = fields.Integer(string="Metabase Question / Card ID")
    public_json_url = fields.Char(string="Public JSON URL", placeholder="https://metabase.yourdomain.com/public/question/....json")
    last_sync = fields.Datetime(string="Last Synced", readonly=True)
    active = fields.Boolean(default=True)

    def _fetch_rows(self):
        self.ensure_one()
        headers = {
            "Accept": "application/json",
            "User-Agent": "Odoo-Metabase-Sync/17.0",
        }
        if self.auth_mode == "api_key":
            if not (self.base_url and self.api_key and self.card_id):
                raise UserError("Fill in Base URL, API Key, and Question/Card ID in the Metabase Connector.")
            base = self.base_url.rstrip("/")
            cid = int(self.card_id)
            headers["x-api-key"] = self.api_key.strip()
            headers["Content-Type"] = "application/json"

            today_ist = (datetime.utcnow() + timedelta(hours=5, minutes=30)).date()
            month_start = today_ist.replace(day=1)
            date_values = {
                "start_date": month_start.isoformat(),
                "end_date": today_ist.isoformat(),
            }

            params = []
            try:
                meta_req = urllib.request.Request(f"{base}/api/card/{cid}", headers=headers, method="GET")
                with urllib.request.urlopen(meta_req, timeout=10) as meta_resp:
                    card_meta = json.loads(meta_resp.read().decode("utf-8"))
                tags = (
                    card_meta.get("dataset_query", {})
                    .get("native", {})
                    .get("template-tags", {})
                )
                for tag_name, val in date_values.items():
                    tag_info = tags.get(tag_name)
                    if tag_info and tag_info.get("id"):
                        params.append({
                            "id": tag_info["id"],
                            "type": "text",
                            "target": ["variable", ["template-tag", tag_name]],
                            "value": val,
                        })
            except Exception as meta_err:
                _logger.warning("Could not fetch Metabase card metadata for %s, falling back to default SQL dates: %s", cid, meta_err)

            url = f"{base}/api/card/{cid}/query/json"
            payload = json.dumps({"parameters": params}).encode("utf-8")
            req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        else:
            if not self.public_json_url:
                raise UserError("Fill in the Public JSON URL in the Metabase Connector.")
            req = urllib.request.Request(self.public_json_url.strip(), headers=headers, method="GET")

        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                rows = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", errors="replace").strip()
            except Exception:
                pass
            raise UserError(f"Metabase HTTP {e.code} ({e.reason}): {detail or 'Check API key / Question permissions'}")
        except Exception as e:
            raise UserError(f"Metabase connection failed: {e}")

        if not isinstance(rows, list):
            raise UserError("Metabase returned an unexpected format (expected a JSON list of rows).")
        return rows

    def action_sync_now(self):
        self.ensure_one()
        self.env["clinic.clinic"].sudo()._cron_sync_clinic_performance(raise_on_missing=True, config=self)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Metabase Synced",
                "message": "Clinic performance metrics updated successfully.",
                "type": "success",
                "sticky": False,
            },
        }


class ClinicMonthlyPerformance(models.Model):
    _name = "clinic.monthly.performance"
    _description = "Clinic Monthly Performance Archive"
    _order = "month_date desc, clinic_id"

    clinic_id = fields.Many2one("clinic.clinic", string="Clinic", required=True, ondelete="cascade", index=True)
    month_date = fields.Date(string="Month", required=True, index=True)
    target_amount = fields.Float(string="Target")
    achieved_amount = fields.Float(string="Achieved")
    ppc = fields.Float(string="PPC")
    recovery = fields.Float(string="Recovery (%)")
    happiness_score = fields.Float(string="Happiness Score")
    pptc = fields.Float(string="PPTC")
    npc = fields.Float(string="NPC")
    ext_1_20 = fields.Float(string="EXT (1-20)")
    ext_20_plus = fields.Float(string="EXT (20+)")
    conversions = fields.Float(string="Conversions")

    _sql_constraints = [
        ("uniq_clinic_month", "UNIQUE(clinic_id, month_date)", "Monthly performance record already exists for this clinic and month."),
    ]


class Clinic(models.Model):
    _name = "clinic.clinic"
    _description = "Clinic"

    name = fields.Char(string="Clinic Name", required=True)
    address = fields.Text(string="Address", required=True)
    code = fields.Char(string="Clinic Code", required=True)
    phone = fields.Char(string="Phone Number", required=True)
    region_id = fields.Many2one("clinic.region")
    warehouse_id = fields.Many2one("stock.warehouse", string="Warehouse", readonly=True)
    pos_config_id = fields.Many2one("pos.config", string="Point of Sale", readonly=True)
    date_created = fields.Datetime(string="Date Created", readonly=True, default=lambda self: self._ist_date())

    is_sub_clinic = fields.Boolean(string="Is Sub Clinic", default=False)
    is_closed = fields.Boolean(string="Is Closed", default=False)

    # --- Monthly Performance Fields ---
    monthly_target = fields.Float(string="Target", default=0.0)
    monthly_achieved = fields.Float(string="Achieved", compute="_compute_monthly_achieved", store=True)
    target_pct = fields.Integer(string="Target %", compute="_compute_monthly_achieved", store=True)
    ppc = fields.Float(string="PPC", default=0.0)
    recovery = fields.Float(string="Recovery", default=0.0)
    happiness_score = fields.Float(string="Happiness Score", default=0.0)
    pptc = fields.Float(string="PPTC", default=0.0)
    npc = fields.Float(string="NPC", default=0.0)
    ext_1_20 = fields.Float(string="EXT (1-20)", default=0.0)
    ext_20_plus = fields.Float(string="EXT (20+)", default=0.0)
    conversions = fields.Float(string="Conversions", default=0.0)
    performance_history_ids = fields.One2many("clinic.monthly.performance", "clinic_id", string="Monthly History")

    _sql_constraints = [
        ('cons_unique_code', 'UNIQUE(code)', 'Code already exists!'),
    ]

    def init(self):
        super().init()
        clinics = self.sudo().search([])
        if clinics:
            clinics._refresh_stored_achieved()

    def _ist_date(self):
        return (datetime.utcnow() + timedelta(hours=5, minutes=30)).date()

    def _get_clinic_move_domain(self, clinic_ids, date_from, date_to):
        Move = self.env["account.move"]
        domain = [
            ("state", "=", "posted"),
            ("move_type", "in", ("out_invoice", "out_refund")),
            ("payment_state", "in", ("paid", "in_payment", "partial")),
            ("invoice_date", ">=", date_from),
            ("invoice_date", "<", date_to),
        ]
        if "clinic_id" in Move._fields:
            domain.append(("clinic_id", "in", clinic_ids))
        elif "clinic_id" in self.env["res.partner"]._fields:
            domain += ["|", ("pos_order_ids.config_id.clinic_id", "in", clinic_ids), ("partner_id.clinic_id", "in", clinic_ids)]
        else:
            domain.append(("pos_order_ids.config_id.clinic_id", "in", clinic_ids))
        return domain

    def _get_achieved_map_for_month(self, month_start):
        next_month = (month_start.replace(day=28) + timedelta(days=4)).replace(day=1)
        valid_clinics = self.filtered(lambda c: isinstance(c.id, int))
        totals = {c.id: 0.0 for c in valid_clinics}
        if not valid_clinics:
            return totals

        Move = self.env["account.move"].sudo()
        has_move_clinic = "clinic_id" in Move._fields
        has_partner_clinic = "clinic_id" in self.env["res.partner"]._fields
        pos_inv_col = (
            Move._fields["pos_order_ids"].inverse_name
            if "pos_order_ids" in Move._fields
            else None
        )

        coalesce_parts = []
        joins = []
        if has_move_clinic:
            coalesce_parts.append("am.clinic_id")
        if pos_inv_col:
            joins.append(f"""
                LEFT JOIN LATERAL (
                    SELECT po.config_id
                    FROM pos_order po
                    WHERE po.{pos_inv_col} = am.id
                    ORDER BY po.id ASC
                    LIMIT 1
                ) po_lat ON TRUE
                LEFT JOIN pos_config pc ON pc.id = po_lat.config_id
            """)
            coalesce_parts.append("pc.clinic_id")
        if has_partner_clinic:
            joins.append("LEFT JOIN res_partner rp ON rp.id = am.partner_id")
            coalesce_parts.append("rp.clinic_id")

        if not coalesce_parts:
            return totals

        clinic_expr = f"COALESCE({', '.join(coalesce_parts)})"
        query = f"""
            SELECT
                {clinic_expr} AS cid,
                COALESCE(SUM(
                    CASE
                        WHEN am.move_type = 'out_refund'
                            THEN -ABS(COALESCE(am.amount_total, 0) - COALESCE(am.amount_residual, 0))
                        ELSE (COALESCE(am.amount_total, 0) - COALESCE(am.amount_residual, 0))
                    END
                ), 0) AS total_collected
            FROM account_move am
            {''.join(joins)}
            WHERE am.state = 'posted'
              AND am.move_type IN ('out_invoice', 'out_refund')
              AND am.payment_state IN ('paid', 'in_payment', 'partial')
              AND am.invoice_date >= %s
              AND am.invoice_date < %s
              AND {clinic_expr} = ANY(%s)
            GROUP BY 1
        """
        self.env.cr.execute(query, (month_start, next_month, list(totals.keys())))
        for cid, collected in self.env.cr.fetchall():
            if cid in totals:
                totals[cid] = round(float(collected or 0.0), 2)

        return totals

    def _refresh_stored_achieved(self):
        valid = self.sudo().filtered(lambda c: isinstance(c.id, int))
        if not valid:
            return
        month_start = valid[:1]._ist_date().replace(day=1)
        totals_by_clinic = valid._get_achieved_map_for_month(month_start)
        for rec in valid:
            achieved = totals_by_clinic.get(rec.id, 0.0)
            pct = min(100, round((achieved / rec.monthly_target) * 100)) if rec.monthly_target > 0 else 0
            if rec.monthly_achieved != achieved or rec.target_pct != pct:
                super(Clinic, rec).write({"monthly_achieved": achieved, "target_pct": pct})

    @api.depends("monthly_target")
    def _compute_monthly_achieved(self):
        month_start = self._ist_date().replace(day=1)
        totals_by_clinic = self._get_achieved_map_for_month(month_start)
        for rec in self:
            achieved = totals_by_clinic.get(rec.id, 0.0)
            rec.monthly_achieved = achieved
            rec.target_pct = min(100, round((achieved / rec.monthly_target) * 100)) if rec.monthly_target > 0 else 0

    def _upsert_month_snapshot(self, month_start):
        Perf = self.env["clinic.monthly.performance"].sudo()
        achieved_map = self._get_achieved_map_for_month(month_start)
        existing_by_clinic = {
            snap.clinic_id.id: snap
            for snap in Perf.search([("clinic_id", "in", self.ids), ("month_date", "=", month_start)])
        }
        to_create = []
        for rec in self:
            achieved = achieved_map.get(rec.id, 0.0)
            pct = min(100, round((achieved / rec.monthly_target) * 100)) if rec.monthly_target > 0 else 0
            if rec.monthly_achieved != achieved or rec.target_pct != pct:
                super(Clinic, rec).write({"monthly_achieved": achieved, "target_pct": pct})
            vals = {
                "target_amount": rec.monthly_target,
                "achieved_amount": achieved,
                "ppc": rec.ppc,
                "recovery": rec.recovery,
                "happiness_score": rec.happiness_score,
                "pptc": rec.pptc,
                "npc": rec.npc,
                "ext_1_20": rec.ext_1_20,
                "ext_20_plus": rec.ext_20_plus,
                "conversions": rec.conversions,
            }
            existing = existing_by_clinic.get(rec.id)
            if existing:
                existing.write(vals)
            else:
                to_create.append({"clinic_id": rec.id, "month_date": month_start, **vals})
        if to_create:
            Perf.create(to_create)

    def write(self, vals):
        res = super().write(vals)
        if not self.env.context.get("skip_perf_snapshot"):
            tracked = ("monthly_target", "ppc", "recovery", "happiness_score", "pptc", "npc", "ext_1_20", "ext_20_plus", "conversions")
            if any(k in vals for k in tracked):
                self._upsert_month_snapshot(self._ist_date().replace(day=1))
        return res

    def action_sync_metabase_performance(self):
        self.sudo()._cron_sync_clinic_performance(raise_on_missing=True)
        return {"type": "ir.actions.client", "tag": "reload"}

    @api.model
    def _cron_sync_clinic_performance(self, raise_on_missing=False, config=None):
        ICP = self.env["ir.config_parameter"].sudo()
        today_ist = self._ist_date()
        current_month_start = today_ist.replace(day=1)
        current_ym = current_month_start.strftime("%Y-%m")
        last_ym = ICP.get_param("clinic_management.last_perf_month")

        all_clinics = self.sudo().search([])

        if last_ym and last_ym != current_ym:
            prev_month_start = fields.Date.from_string(f"{last_ym}-01")
            all_clinics._upsert_month_snapshot(prev_month_start)
            all_clinics.with_context(skip_perf_snapshot=True).write({
                "monthly_target": 0.0,
                "ppc": 0.0,
                "recovery": 0.0,
                "happiness_score": 0.0,
                "pptc": 0.0,
                "npc": 0.0,
                "ext_1_20": 0.0,
                "ext_20_plus": 0.0,
                "conversions": 0.0,
            })
        if last_ym != current_ym:
            ICP.set_param("clinic_management.last_perf_month", current_ym)

        connector = config or self.env["clinic.metabase.config"].sudo().search([("active", "=", True)], limit=1)
        if not connector:
            if raise_on_missing:
                raise UserError("Configure an active Metabase Connector under Clinics > Metabase Connector first.")
            return True

        def _to_num(val):
            if val is None or val == "":
                return 0.0
            if isinstance(val, (int, float)):
                return float(val)
            cleaned = str(val).replace("₹", "").replace("%", "").replace(",", "").strip()
            try:
                return float(cleaned)
            except ValueError:
                return 0.0

        def _pick(row_dict, *keys):
            for k in keys:
                if k in row_dict and row_dict[k] is not None and row_dict[k] != "":
                    return _to_num(row_dict[k])
            return 0.0

        rows = connector._fetch_rows()
        clinic_by_code = {(c.code or "").strip().upper(): c for c in all_clinics if c.code}
        clinic_by_name = {(c.name or "").strip().lower(): c for c in all_clinics if c.name}

        for row in rows:
            if not isinstance(row, dict):
                continue
            cname_raw = str(row.get("Clinic Name") or row.get("clinic_name") or "").strip()
            if cname_raw.upper() == "GRAND TOTAL":
                continue
            code = str(row.get("clinic_code") or row.get("code") or "").strip().upper()
            clinic = clinic_by_code.get(code) or clinic_by_name.get(cname_raw.lower())
            if not clinic:
                continue
            new_vals = {
                "ppc": _pick(row, "ppc", "Net PPC (₹)", "net_ppc"),
                "recovery": _pick(row, "recovery", "Recovery (%)"),
                "happiness_score": _pick(row, "happiness_score", "Happiness Score"),
                "pptc": _pick(row, "pptc", "1 Therapy Taken %", "PC %"),
                "npc": _pick(row, "npc", "NPC (₹)"),
                "ext_1_20": _pick(row, "ext_1_20", "1-20", "Extension Eligible Patients"),
                "ext_20_plus": _pick(row, "ext_20_plus", "20+", "Treatment Extensions (21+ Package Sessions)", "Extension %"),
                "conversions": _pick(row, "conversions", "Conversion %", "Total Unique Converted Patients"),
            }
            changed = {k: v for k, v in new_vals.items() if getattr(clinic, k) != v}
            if changed:
                clinic.with_context(skip_perf_snapshot=True).write(changed)

        connector.sudo().write({"last_sync": fields.Datetime.now()})
        all_clinics._upsert_month_snapshot(current_month_start)
        return True

    @api.model
    def create(self, vals):
        clinic = super(Clinic, self).create(vals)
        warehouse = self.env["stock.warehouse"].create({
            "name": clinic.name + " " + clinic.code + " Warehouse",
            "code": (clinic.code[:4]).upper(),
            "company_id": self.env.company.id,
            "clinic_id": clinic.id,
        })
        pos_config = self.env["pos.config"].create({
            "name": clinic.name + " " + clinic.code + " POS",
            "warehouse_id": warehouse.id,
            "company_id": self.env.company.id,
            "clinic_id": clinic.id,
        })
        clinic.warehouse_id = warehouse.id
        clinic.pos_config_id = pos_config.id
        return clinic

    def action_open_clinic_dashboard(self):
        self.ensure_one()
        return {
            'type': 'ir.actions.act_window',
            'name': 'Clinic Dashboard',
            'res_model': 'clinic.dashboard',
            'view_mode': 'form',
            'target': 'current',
            'context': {
                'default_clinic_id': self.id,
            }
        }
