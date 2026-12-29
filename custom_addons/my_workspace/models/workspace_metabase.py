import json
import logging
import urllib.error
import urllib.request
from odoo import api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)


class WorkspaceMetabaseConfig(models.Model):
    _name = "workspace.metabase.config"
    _description = "Metabase Connection Settings"

    name = fields.Char(default="Production Metabase", required=True)
    base_url = fields.Char(string="Metabase Base URL", required=True, placeholder="https://metabase.yourdomain.com")
    api_key = fields.Char(string="Metabase API Key (x-api-key)", help="Preferred for Metabase v0.47+")
    username = fields.Char(string="Fallback Username")
    password = fields.Char(string="Fallback Password")
    active = fields.Boolean(default=True)

    def _get_headers(self):
        self.ensure_one()
        headers = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.api_key:
            headers["x-api-key"] = self.api_key.strip()
            return headers
        if self.username and self.password:
            req = urllib.request.Request(
                f"{self.base_url.rstrip('/')}/api/session",
                data=json.dumps({"username": self.username, "password": self.password}).encode("utf-8"),
                headers=headers,
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=15) as resp:
                payload = json.loads(resp.read().decode("utf-8"))
                headers["X-Metabase-Session"] = payload["id"]
                return headers
        raise UserError("Configure either a Metabase API Key or Username/Password first.")

    def fetch_card_rows(self, card_id):
        self.ensure_one()
        url = f"{self.base_url.rstrip('/')}/api/card/{int(card_id)}/query/json"
        req = urllib.request.Request(url, data=b"{}", headers=self._get_headers(), method="POST")
        try:
            with urllib.request.urlopen(req, timeout=25) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise UserError(f"Metabase Card #{card_id} HTTP {e.code}: {e.reason}")
        except Exception as e:
            raise UserError(f"Metabase connection failed: {e}")


class WorkspaceMetabaseCard(models.Model):
    _name = "workspace.metabase.card"
    _description = "Program Manager Metabase KPI Binding"
    _order = "department_id, sequence, id"

    name = fields.Char(string="KPI Column Label", required=True)
    sequence = fields.Integer(default=10)
    department_id = fields.Many2one("workspace.department", required=True, ondelete="cascade")
    metabase_card_id = fields.Integer(string="Metabase Question ID", required=True)
    join_field = fields.Selection(
        [
            ("user_email", "Match by User Email (login)"),
            ("user_id", "Match by Odoo User ID"),
            ("clinic_code", "Match by Clinic Code"),
        ],
        default="user_email",
        required=True,
    )
    sql_join_column = fields.Char(string="Metabase Join Column Name", default="user_email", required=True)
    sql_value_column = fields.Char(string="Metabase Metric Column Name", default="metric_value", required=True)
    sql_status_column = fields.Char(string="Optional Status Column Name", help="Leave blank to compute via thresholds")
    unit_suffix = fields.Char(string="Unit / Suffix", default="")
    threshold_direction = fields.Selection(
        [
            ("higher_better", "Higher is Better (Green >= Target)"),
            ("lower_better", "Lower is Better (Green <= Target)"),
        ],
        default="higher_better",
        required=True,
    )
    green_threshold = fields.Float(string="Green Threshold", default=90.0)
    amber_threshold = fields.Float(string="Amber Threshold", default=75.0)
    last_sync_at = fields.Datetime(readonly=True)
    last_sync_status = fields.Char(readonly=True)
    active = fields.Boolean(default=True)

    def _evaluate_sla(self, val, raw_status=None):
        if raw_status and str(raw_status).lower() in ("green", "amber", "red"):
            return str(raw_status).lower()
        if self.threshold_direction == "higher_better":
            if val >= self.green_threshold:
                return "green"
            if val >= self.amber_threshold:
                return "amber"
            return "red"
        else:
            if val <= self.green_threshold:
                return "green"
            if val <= self.amber_threshold:
                return "amber"
            return "red"

    def action_sync_card(self):
        config = self.env["workspace.metabase.config"].search([("active", "=", True)], limit=1)
        if not config:
            raise UserError("No active Metabase connection found in My Workspace > Program Manager Setup.")
        Node = self.env["workspace.org.node"]
        Snapshot = self.env["workspace.kpi.snapshot"]

        for card in self:
            rows = config.fetch_card_rows(card.metabase_card_id)
            nodes = Node.search([("department_id", "=", card.department_id.id), ("active", "=", True)])
            lookup = {}
            for n in nodes:
                if card.join_field == "user_email" and n.user_id.login:
                    lookup[n.user_id.login.strip().lower()] = n
                elif card.join_field == "user_id":
                    lookup[str(n.user_id.id)] = n
                elif card.join_field == "clinic_code" and n.clinic_code:
                    lookup[n.clinic_code.strip().lower()] = n

            matched = 0
            for row in rows:
                raw_key = row.get(card.sql_join_column)
                if raw_key is None:
                    continue
                node = lookup.get(str(raw_key).strip().lower())
                if not node:
                    continue
                try:
                    val = float(row.get(card.sql_value_column) or 0.0)
                except (TypeError, ValueError):
                    val = 0.0
                raw_status = row.get(card.sql_status_column) if card.sql_status_column else None
                sla = card._evaluate_sla(val, raw_status)

                existing = Snapshot.search(
                    [("node_id", "=", node.id), ("card_id", "=", card.id)], limit=1
                )
                vals = {
                    "node_id": node.id,
                    "department_id": card.department_id.id,
                    "card_id": card.id,
                    "title": card.name,
                    "numeric_value": val,
                    "display_value": f"{val:g}{card.unit_suffix or ''}",
                    "sla_state": sla,
                    "source_type": "metabase",
                    "synced_at": fields.Datetime.now(),
                }
                if existing:
                    existing.write(vals)
                else:
                    Snapshot.create(vals)
                matched += 1

            card.write({
                "last_sync_at": fields.Datetime.now(),
                "last_sync_status": f"OK ({matched}/{len(rows)} rows matched)",
            })

    @api.model
    def cron_sync_all_cards(self):
        cards = self.search([("active", "=", True)])
        if cards:
            cards.action_sync_card()


class WorkspaceKpiSnapshot(models.Model):
    _name = "workspace.kpi.snapshot"
    _description = "Workspace KPI & Manual Task Ledger Entry"
    _order = "sla_rank, id desc"

    node_id = fields.Many2one("workspace.org.node", required=True, ondelete="cascade", index=True)
    department_id = fields.Many2one("workspace.department", required=True, index=True)
    card_id = fields.Many2one("workspace.metabase.card", ondelete="cascade", index=True)
    title = fields.Char(required=True)
    source_type = fields.Selection([("metabase", "Metabase"), ("manual", "Manual OKR")], default="metabase")
    numeric_value = fields.Float(default=0.0)
    target_value = fields.Float(default=100.0)
    display_value = fields.Char(default="0")
    sla_state = fields.Selection(
        [("green", "On Track"), ("amber", "Watch"), ("red", "Breach")],
        default="green",
        required=True,
    )
    sla_rank = fields.Integer(compute="_compute_sla_rank", store=True)
    is_completed = fields.Boolean(default=False)
    is_escalated = fields.Boolean(default=False)
    synced_at = fields.Datetime(default=fields.Datetime.now)

    @api.depends("sla_state", "is_escalated")
    def _compute_sla_rank(self):
        for rec in self:
            if rec.is_escalated or rec.sla_state == "red":
                rec.sla_rank = 1
            elif rec.sla_state == "amber":
                rec.sla_rank = 2
            else:
                rec.sla_rank = 3

    def action_toggle_complete(self):
        for rec in self:
            rec.is_completed = not rec.is_completed
            if rec.is_completed:
                rec.sla_state = "green"
                rec.is_escalated = False
            else:
                rec.sla_state = "amber"

    def action_toggle_escalate(self):
        for rec in self:
            rec.is_escalated = not rec.is_escalated

    @api.model
    def create_manual_kpi(self, node_id, title, target_label="Done"):
        """Writes strictly to workspace.kpi.snapshot; never touches external models."""
        node = self.env["workspace.org.node"].browse(int(node_id))
        if not node.exists() or not title:
            raise UserError("Select an owner node and enter a KPI / deliverable title.")
        return self.create({
            "node_id": node.id,
            "department_id": node.department_id.id,
            "title": title.strip(),
            "source_type": "manual",
            "display_value": target_label.strip() or "In Progress",
            "sla_state": "amber",
            "is_completed": False,
        }).id

    @api.model
    def get_dashboard_payload(self, department_code="ALL", root_node_id=False):
        Node = self.env["workspace.org.node"]
        Dept = self.env["workspace.department"]
        Card = self.env["workspace.metabase.card"]

        visible_node_ids = Node.get_visible_subtree_ids(root_node_id)
        domain = [("node_id", "in", visible_node_ids)]
        if department_code and department_code != "ALL":
            domain.append(("department_id.code", "=", department_code))

        nodes = Node.browse(visible_node_ids)
        if department_code and department_code != "ALL":
            nodes = nodes.filtered(lambda n: n.department_id.code == department_code)

        snapshots = self.search(domain)
        snap_by_node = {}
        for s in snapshots:
            snap_by_node.setdefault(s.node_id.id, []).append({
                "id": s.id,
                "card_id": s.card_id.metabase_card_id if s.card_id else False,
                "title": s.title,
                "source_type": s.source_type,
                "display_value": s.display_value,
                "sla_state": s.sla_state,
                "is_completed": s.is_completed,
                "is_escalated": s.is_escalated,
            })

        rows = []
        for n in nodes:
            node_metrics = snap_by_node.get(n.id, [])
            worst_sla = "green"
            if any(m["sla_state"] == "red" or m["is_escalated"] for m in node_metrics):
                worst_sla = "red"
            elif any(m["sla_state"] == "amber" for m in node_metrics):
                worst_sla = "amber"
            rows.append({
                "node_id": n.id,
                "name": n.name,
                "user_name": n.user_id.name,
                "user_email": n.user_id.login,
                "department_code": n.department_id.code,
                "department_name": n.department_id.name,
                "tracking_mode": n.department_id.tracking_mode,
                "role_level": n.role_level,
                "parent_name": n.parent_id.user_id.name if n.parent_id else "Top Level",
                "clinic_code": n.clinic_code or "HQ",
                "worst_sla": worst_sla,
                "metrics": node_metrics,
            })

        total_metrics = len(snapshots)
        green_count = len(snapshots.filtered(lambda s: s.sla_state == "green"))
        amber_count = len(snapshots.filtered(lambda s: s.sla_state == "amber"))
        red_count = len(snapshots.filtered(lambda s: s.sla_state == "red" or s.is_escalated))

        all_nodes = Node.browse(Node.get_visible_subtree_ids(False))
        hierarchy_list = []
        for n in all_nodes:
            depth = len([p for p in (n.parent_path or "").split("/") if p]) - 1
            hierarchy_list.append({
                "id": n.id,
                "name": n.name,
                "user_name": n.user_id.name,
                "role_level": n.role_level,
                "parent_id": n.parent_id.id or False,
                "department_code": n.department_id.code,
                "depth": max(0, min(depth, 4)),
            })

        return {
            "summary": {
                "active_nodes": len(rows),
                "on_track_pct": round((green_count / total_metrics) * 100, 1) if total_metrics else 100.0,
                "amber_count": amber_count,
                "red_count": red_count,
            },
            "departments": [
                {
                    "id": d.id,
                    "name": d.name,
                    "code": d.code,
                    "tracking_mode": d.tracking_mode,
                    "node_count": len(all_nodes.filtered(lambda x: x.department_id.id == d.id)),
                }
                for d in Dept.search([])
            ],
            "hierarchy": hierarchy_list,
            "cards": [
                {
                    "id": c.id,
                    "name": c.name,
                    "metabase_card_id": c.metabase_card_id,
                    "department_code": c.department_id.code,
                    "last_sync_status": c.last_sync_status or "Not synced yet",
                }
                for c in Card.search([])
            ],
            "rows": rows,
        }
