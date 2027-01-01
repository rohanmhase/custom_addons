from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError
import re
from datetime import timedelta
from odoo.tools.safe_eval import safe_eval



class WorkspaceTab(models.Model):
    _name = "workspace.tab"
    _description = "Dynamic Workspace Top Navigation Tab"
    _order = "department_id, sequence, id"

    name = fields.Char(required=True)
    code = fields.Char(required=True, index=True)
    sequence = fields.Integer(default=10)
    department_id = fields.Many2one("workspace.department", required=True, ondelete="cascade", index=True)
    tab_type = fields.Selection(
        [
            ("tiles", "To-Do Tiles & Queue"),
            ("odoo_action", "Odoo Action"),
            ("metabase", "Metabase Reports"),
        ],
        default="tiles",
        required=True,
    )
    target_ref = fields.Char(help="XML ID of ir.actions.* (for odoo_action) or Metabase dashboard/card ID")
    active = fields.Boolean(default=True)


class WorkspaceTile(models.Model):
    _name = "workspace.tile"
    _description = "Configurable Workspace KPI Tile & Queue"
    _order = "sequence, id"

    name = fields.Char(required=True)
    code = fields.Char(required=True, index=True)
    sequence = fields.Integer(default=10)
    active = fields.Boolean(default=True)
    accent_color = fields.Selection(
        [("neutral", "Neutral"), ("blue", "Blue"), ("amber", "Amber"), ("green", "Green"), ("red", "Red")],
        default="neutral",
    )
    subtitle = fields.Char(help="Short caption under the KPI count or table header")
    table_subtitle = fields.Char(help="Right-side hint in the table header, e.g. '3 or fewer sessions left'")
    department_ids = fields.Many2many("workspace.department", string="Visible Departments")

    source_type = fields.Selection(
        [
            ("domain", "Odoo Domain (Manager-Safe)"),
            ("sql", "Parameterized Read-Only SQL (Admin Only)"),
            ("metabase", "Metabase Card"),
        ],
        default="domain",
        required=True,
    )
    res_model = fields.Char(string="Target Model", default="clinic.patient")
    domain = fields.Char(string="Filter Domain", default="[]")
    count_mode = fields.Selection([("count", "Record Count"), ("sum", "Sum Field")], default="count")
    sum_field = fields.Char(string="Sum Field Name")
    sql_query = fields.Text(
        string="Read-Only SQL",
        help="Must reference %(clinic_ids)s. Executed inside READ ONLY transaction with 5s timeout.",
    )
    metabase_card_id = fields.Many2one("workspace.metabase.card", string="Linked Metabase Card")

    auto_done_label = fields.Char(string="Auto-Done Rule Label", help="Displayed above the drill-down table")
    clinic_field_path = fields.Char(
        string="Clinic Field Path",
        help="Optional dotted path to resolve clinic (e.g. patient_id.base_clinic_id). Leave blank for auto-detection.",
    )
    owner_log_model = fields.Char(
        string="Last-Touch Log Model",
        help="Optional model to find last touch per department (e.g. bm.followup.log)",
    )
    owner_link_field = fields.Char(
        string="Log Link Field",
        default="patient_id",
        help="Many2one field on the log model pointing to the target record",
    )
    owner_user_field = fields.Char(
        string="Log User Field",
        default="create_uid",
        help="User field on the log model representing who touched the record",
    )
    auto_create_activity = fields.Boolean(
        string="Auto-Create To-Do Activity",
        default=False,
        help="Automatically create/sync a mail.activity for the resolved owner on pending records",
    )
    auto_done_domain = fields.Char(string="Auto-Done Domain", help="Rows matching this domain show as Done")

    is_recurring = fields.Boolean(string="Recurring Follow-Up", default=False)
    repeat_every_days = fields.Integer(string="Repeat Every (Days)", default=3)
    anchor_date_field = fields.Char(
        string="Anchor Date Field",
        help="e.g. pet_last_contact_date or latest log date; row re-enters Pending once today >= anchor + repeat_every_days",
    )

    row_action_method = fields.Char(
        string="Row Click Method",
        help="Method on target model, e.g. action_open_pitching, action_open_bm_followup",
    )
    force_modal = fields.Boolean(string="Open Row Action in Modal", default=False)

    column_ids = fields.One2many("workspace.tile.column", "tile_id", string="Table Columns")
    sla_rule_ids = fields.One2many("workspace.sla.rule", "tile_id", string="SLA / Escalation Rules")

    @api.constrains("source_type", "sql_query")
    def _check_sql_safety(self):
        forbidden = ("insert ", "update ", "delete ", "drop ", "alter ", "truncate ", "grant ", "revoke ")
        for rec in self:
            if rec.source_type != "sql":
                continue
            if not self.env.user.has_group("my_workspace.group_my_workspace_admin"):
                raise AccessError("Only System Administrators can create or modify SQL-based tiles.")
            q = (rec.sql_query or "").strip()
            if not q:
                raise ValidationError("SQL query is required when Source Type is SQL.")
            ql = q.lower()
            if not (ql.startswith("select ") or ql.startswith("with ")):
                raise ValidationError("Only SELECT / WITH read-only queries are allowed.")
            if any(tok in ql for tok in forbidden):
                raise ValidationError("Write/DDL keywords are forbidden in workspace tile SQL.")
            if "%(clinic_ids)s" not in q:
                raise ValidationError("SQL must bind %(clinic_ids)s to enforce clinic scoping.")

    def _check_can_manage_tiles(self):
        if self.env.user.has_group("my_workspace.group_my_workspace_admin"):
            return
        nodes = self.env["workspace.org.node"].search([("user_id", "=", self.env.uid), ("active", "=", True)])
        rules = self.env["workspace.access.rule"].search([("active", "=", True), ("can_edit_tiles", "=", True)])
        allowed_keys = {(r.department_id.id, r.role_level) for r in rules}
        if not any((n.department_id.id, n.role_level) in allowed_keys for n in nodes):
            raise AccessError("You do not have permission to edit To-Do Cards. Ask an Admin to enable 'Can Edit Non-SQL Tiles' on your Access Rule.")

    @api.model_create_multi
    def create(self, vals_list):
        self._check_can_manage_tiles()
        for vals in vals_list:
            if not vals.get("code") and vals.get("name"):
                slug = re.sub(r"[^a-z0-9]+", "_", vals["name"].lower()).strip("_")
                vals["code"] = slug or "custom_card"
        return super().create(vals_list)

    def write(self, vals):
        self._check_can_manage_tiles()
        if ("sql_query" in vals or vals.get("source_type") == "sql") and not self.env.user.has_group(
            "my_workspace.group_my_workspace_admin"
        ):
            raise AccessError("Only System Administrators can edit SQL tiles.")
        return super().write(vals)

    def unlink(self):
        self._check_can_manage_tiles()
        return super().unlink()

    def execute_readonly_sql(self, clinic_ids, limit=50):
        self.ensure_one()
        if self.source_type != "sql" or not self.sql_query:
            return []
        if not clinic_ids:
            return []
        # shortcut: runs in current cursor with SET LOCAL READ ONLY; move to replica if RDS load spikes
        self.env.cr.execute("SAVEPOINT ws_tile_sql")
        try:
            self.env.cr.execute("SET LOCAL TRANSACTION READ ONLY")
            self.env.cr.execute("SET LOCAL statement_timeout = '5000'")
            query = f"SELECT * FROM ({self.sql_query.rstrip(';')}) AS ws_sub LIMIT %(ws_limit)s"
            self.env.cr.execute(query, {"clinic_ids": tuple(clinic_ids), "ws_limit": int(limit)})
            cols = [d[0] for d in self.env.cr.description]
            rows = [dict(zip(cols, r)) for r in self.env.cr.fetchall()]
            self.env.cr.execute("RELEASE SAVEPOINT ws_tile_sql")
            return rows
        except Exception:
            self.env.cr.execute("ROLLBACK TO SAVEPOINT ws_tile_sql")
            raise

    @api.model
    def _resolve_user_scope(self, department_code=False, selected_clinic_id=False, preview_node_id=False):
        Node = self.env["workspace.org.node"]
        Dept = self.env["workspace.department"]
        is_admin = self.env.user.has_group("my_workspace.group_my_workspace_admin")
        preview_node = (
            Node.browse(int(preview_node_id))
            if (is_admin and preview_node_id and Node.browse(int(preview_node_id)).exists())
            else Node.browse()
        )
        if preview_node:
            user_nodes = preview_node
            subtree_ids = Node.get_visible_subtree_ids(preview_node.id)
        else:
            user_nodes = Node.search([("user_id", "=", self.env.uid), ("active", "=", True)])
            subtree_ids = Node.get_visible_subtree_ids(False)
        subtree_nodes = Node.browse(subtree_ids)

        clinic_codes = []
        for raw in subtree_nodes.mapped("clinic_code"):
            if raw:
                clinic_codes.extend([x.strip() for x in raw.split(",") if x.strip()])
        clinic_codes = list(dict.fromkeys(clinic_codes))
        user_clinic_ids = set()
        if "clinic_ids" in self.env["res.users"]._fields:
            user_clinic_ids = set(subtree_nodes.mapped("user_id.clinic_ids").ids)
        clinic_ids = []
        is_clinic_admin = self.env.user.has_group("clinic_management.group_clinic_administrator")
        has_all_clinics_access = (is_admin or is_clinic_admin) and not preview_node

        Clinic = self.env.get("clinic.clinic")
        if Clinic is not None:
            if has_all_clinics_access:
                clinic_ids = Clinic.sudo().search([]).ids
            elif preview_node and not clinic_codes and not user_clinic_ids:
                clinic_ids = Clinic.sudo().search([]).ids
            else:
                found_ids = set(user_clinic_ids)
                if clinic_codes:
                    domain = [("name", "in", clinic_codes)]
                    if "code" in Clinic._fields:
                        domain = ["|", ("code", "in", clinic_codes)] + domain
                    found_ids.update(Clinic.sudo().search(domain).ids)
                clinic_ids = sorted(found_ids)

        is_pm = self.env.user.has_group("my_workspace.group_my_workspace_pm")
        all_departments = Dept.search([("active", "=", True)])
        if is_admin:
            departments = all_departments
        else:
            assigned_dept_ids = set(user_nodes.mapped("department_id").ids) | set(user_nodes.mapped("department_ids").ids)
            departments = all_departments.filtered(lambda d: d.id in assigned_dept_ids) if assigned_dept_ids else all_departments[:1]
        has_reports = len(subtree_ids) > len(user_nodes.ids)
        active_dept = (
            departments.filtered(lambda d: d.code == department_code)[:1]
            or (user_nodes[:1].department_id if user_nodes else False)
            or departments[:1]
        )
        available_clinics = []
        if Clinic is not None and clinic_ids:
            for c in Clinic.sudo().browse(clinic_ids).sorted("name"):
                available_clinics.append({"id": c.id, "name": c.display_name_for_tile or c.name})
        active_clinic_id = int(selected_clinic_id) if selected_clinic_id and int(selected_clinic_id) in clinic_ids else False
        effective_clinic_ids = [active_clinic_id] if active_clinic_id else clinic_ids

        return {
            "user_node": user_nodes[:1],
            "subtree_nodes": subtree_nodes,
            "clinic_ids": effective_clinic_ids,
            "available_clinics": available_clinics,
            "active_clinic_id": active_clinic_id,
            "departments": departments,
            "active_dept": active_dept,
            "is_admin": is_admin,
            "is_pm": is_pm,
            "can_manage_tiles": is_admin or is_pm,
            "can_see_accountability": is_admin or is_pm or has_reports,
            "preview_node_id": preview_node.id if preview_node else False,
        }

    def _eval_domain(self, domain_str, clinic_ids):
        if not domain_str:
            return []
        today = fields.Date.context_today(self)
        return safe_eval(
            domain_str,
            {
                "today": today,
                "clinic_ids": clinic_ids,
                "uid": self.env.uid,
            },
        )

    def _apply_clinic_domain(self, model_obj, domain, clinic_ids):
        if not clinic_ids:
            return domain
        if "base_clinic_id" in model_obj._fields:
            return list(domain) + [("base_clinic_id", "in", clinic_ids)]
        if "clinic_id" in model_obj._fields:
            return list(domain) + [("clinic_id", "in", clinic_ids)]
        return list(domain)

    def _apply_patient_status_domain(self, model_obj, domain, patient_status):
        if not patient_status or patient_status == "all":
            return list(domain)
        if "patient_status" not in model_obj._fields:
            return list(domain)
        # Drop any hardcoded patient_status leaf in the tile domain so the global filter wins
        cleaned = [
            leaf for leaf in domain
            if not (isinstance(leaf, (list, tuple)) and len(leaf) == 3 and leaf[0] == "patient_status")
        ]
        cleaned.append(("patient_status", "=", patient_status))
        return cleaned

    def _patient_status_meta(self, model_obj):
        if "patient_status" not in model_obj._fields:
            return {}, []
        f = model_obj._fields["patient_status"]
        raw = f.selection(model_obj) if callable(f.selection) else f.selection
        labels = {k: v for k, v in (raw or [])}
        options = [{"value": "all", "label": "All Statuses"}] + [
            {"value": k, "label": v} for k, v in (raw or [])
        ]
        return labels, options

    def _format_cell(self, value, display_type):
        if value is False or value is None:
            return "—"
        if isinstance(value, tuple):
            return value[1]
        if display_type == "currency":
            try:
                return f"₹{float(value):,.0f}"
            except (TypeError, ValueError):
                return str(value)
        if display_type == "number":
            try:
                return f"{float(value):g}"
            except (TypeError, ValueError):
                return str(value)
        if display_type == "date":
            return str(value)
        return str(value)

    def _row_is_done(self, rec, auto_done_ids, today):
        if rec.id in auto_done_ids:
            return True
        if self.is_recurring and self.anchor_date_field and self.anchor_date_field in rec._fields:
            anchor = rec[self.anchor_date_field]
            if anchor:
                anchor_date = fields.Date.to_date(anchor)
                return today < (anchor_date + timedelta(days=self.repeat_every_days or 3))
            return False
        return False

    @api.model
    def get_workspace_bootstrap(self, department_code=False, selected_clinic_id=False, preview_node_id=False, patient_status="active"):
        scope = self._resolve_user_scope(department_code, selected_clinic_id, preview_node_id)
        dept = scope["active_dept"]
        clinic_ids = scope["clinic_ids"]
        today = fields.Date.context_today(self)

        tabs = []
        tiles_payload = []
        if dept:
            for t in self.env["workspace.tab"].search(
                [("department_id", "=", dept.id), ("active", "=", True)], order="sequence, id"
            ):
                tabs.append(
                    {
                        "id": t.id,
                        "name": t.name,
                        "code": t.code,
                        "tab_type": t.tab_type,
                        "target_ref": t.target_ref or False,
                    }
                )

            tiles = self.search(
                [("active", "=", True), ("department_ids", "in", [dept.id])], order="sequence, id"
            )
            for tile in tiles:
                count_display = "0"
                error_msg = False
                try:
                    if tile.source_type == "domain":
                        Model = self.env.get(tile.res_model)
                        if Model is None:
                            raise ValidationError(f"Model '{tile.res_model}' not found.")
                        base_dom = self._apply_clinic_domain(
                            Model, tile._eval_domain(tile.domain, clinic_ids), clinic_ids
                        )
                        base_dom = self._apply_patient_status_domain(Model, base_dom, patient_status)
                        if tile.count_mode == "sum" and tile.sum_field and tile.sum_field in Model._fields:
                            res = Model.read_group(base_dom, [f"{tile.sum_field}:sum"], [])
                            total = (res[0].get(tile.sum_field) or 0.0) if res else 0.0
                            count_display = f"₹{total:,.0f}"
                        else:
                            count_display = str(Model.search_count(base_dom))
                    elif tile.source_type == "sql":
                        self.env.cr.execute("SAVEPOINT ws_tile_cnt")
                        try:
                            self.env.cr.execute("SET LOCAL TRANSACTION READ ONLY")
                            self.env.cr.execute("SET LOCAL statement_timeout = '5000'")
                            self.env.cr.execute(
                                f"SELECT COUNT(*) FROM ({tile.sql_query.rstrip(';')}) AS ws_c",
                                {"clinic_ids": tuple(clinic_ids) if clinic_ids else (0,)},
                            )
                            count_display = str(self.env.cr.fetchone()[0])
                            self.env.cr.execute("RELEASE SAVEPOINT ws_tile_cnt")
                        except Exception:
                            self.env.cr.execute("ROLLBACK TO SAVEPOINT ws_tile_cnt")
                            raise
                    elif tile.source_type == "metabase" and tile.metabase_card_id:
                        snap_count = self.env["workspace.kpi.snapshot"].search_count(
                            [("card_id", "=", tile.metabase_card_id.id)]
                        )
                        count_display = str(snap_count)
                except Exception as exc:
                    count_display = "—"
                    error_msg = str(exc)

                tiles_payload.append(
                    {
                        "id": tile.id,
                        "name": tile.name,
                        "code": tile.code,
                        "accent_color": tile.accent_color,
                        "subtitle": tile.subtitle or "",
                        "table_subtitle": tile.table_subtitle or "",
                        "auto_done_label": tile.auto_done_label or "",
                        "source_type": tile.source_type,
                        "count_display": count_display,
                        "is_recurring": tile.is_recurring,
                        "repeat_every_days": tile.repeat_every_days,
                        "has_row_action": bool(tile.row_action_method),
                        "error": error_msg,
                    }
                )

        mb_cards = []
        if dept:
            for c in self.env["workspace.metabase.card"].search(
                [("department_id", "=", dept.id), ("active", "=", True)], order="sequence, id"
            ):
                mb_cards.append(
                    {
                        "id": c.id,
                        "name": c.name,
                        "metabase_card_id": c.metabase_card_id,
                        "last_sync_status": c.last_sync_status or "Not synced yet",
                    }
                )

        preview_nodes = []
        if scope["is_admin"]:
            for n in self.env["workspace.org.node"].search([("active", "=", True)], order="role_rank, department_id, id"):
                person = n.user_id.name if n.user_id else n.name
                dept_code = n.department_id.code if n.department_id else ""
                role_txt = (n.role_level or "").upper()
                tag = f"{dept_code} · {role_txt}" if dept_code and dept_code != role_txt else (dept_code or role_txt)
                preview_nodes.append({
                    "id": n.id,
                    "label": f"{person} ({tag})" if tag else person,
                })

        active_node = scope["user_node"]
        return {
            "user_name": active_node.user_id.name if active_node else self.env.user.name,
            "is_admin": scope["is_admin"],
            "is_pm": scope["is_pm"],
            "can_manage_tiles": scope["can_manage_tiles"],
            "can_see_accountability": scope["can_see_accountability"],
            "preview_node_id": scope["preview_node_id"],
            "preview_nodes": preview_nodes,
            "role_label": (active_node.role_level.upper() if active_node else ("ADMIN" if scope["is_admin"] else "STAFF")),
            "clinic_label": (
                scope["user_node"].clinic_code
                if scope["user_node"] and scope["user_node"].clinic_code
                else "All Clinics"
            ),
            "available_clinics": scope["available_clinics"],
            "active_clinic_id": scope["active_clinic_id"],
            "patient_status": patient_status or "active",
            "patient_status_options": (
                self._patient_status_meta(self.env["clinic.patient"])[1]
                if "clinic.patient" in self.env
                else [
                    {"value": "all", "label": "All Statuses"},
                    {"value": "active", "label": "On Therapy (Active)"},
                    {"value": "visit", "label": "Visit"},
                    {"value": "on_medicine", "label": "On Medication"},
                    {"value": "inactive", "label": "Inactive"},
                ]
            ),
            "today_label": str(today),
            "departments": [{"id": d.id, "name": d.name, "code": d.code} for d in scope["departments"]],
            "active_department": {"id": dept.id, "name": dept.name, "code": dept.code} if dept else False,
            "tabs": tabs,
            "tiles": tiles_payload,
            "metabase_cards": mb_cards,
        }

    @api.model
    def get_tile_rows(self, tile_id, department_code=False, limit=50, offset=0, selected_clinic_id=False, preview_node_id=False, patient_status="active"):
        tile = self.browse(int(tile_id))
        if not tile.exists():
            return {"columns": [], "rows": [], "total": 0, "done_count": 0, "done_pct": 0}

        scope = self._resolve_user_scope(department_code, selected_clinic_id, preview_node_id)
        dept = scope["active_dept"]
        clinic_ids = scope["clinic_ids"]
        today = fields.Date.context_today(self)

        cols = tile.column_ids.filtered(
            lambda c: not c.department_ids or (dept and dept.id in c.department_ids.ids)
        ).sorted("sequence")
        col_meta = [{"key": c.field_name, "label": c.label, "display_type": c.display_type} for c in cols]

        if tile.source_type == "sql":
            raw_rows = tile.execute_readonly_sql(clinic_ids, limit=int(limit))
            if not col_meta and raw_rows:
                col_meta = [
                    {"key": k, "label": k.replace("_", " ").title(), "display_type": "text"}
                    for k in raw_rows[0].keys()
                    if k not in ("id", "is_done")
                ]
            rows = []
            for r in raw_rows:
                cells = [self._format_cell(r.get(c["key"]), c["display_type"]) for c in col_meta]
                rows.append(
                    {
                        "id": r.get("id") or 0,
                        "cells": cells,
                        "is_done": bool(r.get("is_done")),
                    }
                )
            done_cnt = sum(1 for x in rows if x["is_done"])
            pct = round((done_cnt / len(rows)) * 100) if rows else 0
            return {"columns": col_meta, "rows": rows, "total": len(rows), "done_count": done_cnt, "done_pct": pct}

        if tile.source_type != "domain":
            return {"columns": col_meta, "rows": [], "total": 0}

        Model = self.env.get(tile.res_model)
        if Model is None:
            return {"columns": col_meta, "rows": [], "total": 0}

        base_dom = self._apply_clinic_domain(Model, tile._eval_domain(tile.domain, clinic_ids), clinic_ids)
        base_dom = self._apply_patient_status_domain(Model, base_dom, patient_status)
        status_labels, _ = self._patient_status_meta(Model)
        total = Model.search_count(base_dom)
        records = Model.search(base_dom, limit=int(limit), offset=int(offset))

        auto_done_ids = set()
        if tile.auto_done_domain and records:
            done_dom = tile._eval_domain(tile.auto_done_domain, clinic_ids) + [("id", "in", records.ids)]
            auto_done_ids = set(Model.search(done_dom).ids)

        if not col_meta:
            if tile.res_model == "clinic.patient":
                candidates = [
                    ("name", "Patient", "text"),
                    ("remaining_sessions", "Sessions left", "number"),
                    ("last_therapy_date", "Last session", "date"),
                    ("pet_last_contact_date", "Last contact", "date"),
                    ("latest_xray_status", "X-Ray status", "text"),
                ]
                col_meta = [
                    {"key": k, "label": lbl, "display_type": dt}
                    for k, lbl, dt in candidates
                    if k in Model._fields
                ] or [{"key": "display_name", "label": "Record", "display_type": "text"}]
            else:
                col_meta = [{"key": "display_name", "label": "Record", "display_type": "text"}]

        if tile.code == "pitching" and tile.res_model == "clinic.patient":
            if not any(c["key"] == "pitch_type" for c in col_meta):
                pitch_col = {"key": "pitch_type", "label": "Pitch Type", "display_type": "text"}
                if col_meta and col_meta[0]["key"] in ("name", "display_name"):
                    col_meta = [col_meta[0], pitch_col] + col_meta[1:]
                else:
                    col_meta = [pitch_col] + list(col_meta)

        if not any(c["key"] in ("__clinic_name", "clinic_id", "base_clinic_id") for c in col_meta):
            clinic_col = {"key": "__clinic_name", "label": "Clinic", "display_type": "text"}
            if col_meta and col_meta[0]["key"] in ("name", "display_name"):
                col_meta = [col_meta[0], clinic_col] + col_meta[1:]
            else:
                col_meta = [clinic_col] + list(col_meta)

        # Match active SLA rules (tile-specific first, fallback to global)
        sla_rules = self.env["workspace.sla.rule"].search(
            [("active", "=", True), "|", ("tile_id", "=", tile.id), ("tile_id", "=", False)],
            order="overdue_after_hours asc",
        )
        now_dt = fields.Datetime.now()
        user_role = scope["user_node"].role_level if scope["user_node"] else "head"
        role_rank = {"head": 1, "dh": 2, "rm": 3, "cm": 4, "gm": 5, "bm": 6, "cs": 6, "rs": 6, "admin": 7, "dept_lead": 8}

        rows = []
        for rec in records:
            cells = []
            for c in col_meta:
                if c["key"] == "pitch_type":
                    tot_s = rec["total_sessions"] if "total_sessions" in rec._fields else 0
                    rem_s = rec["remaining_sessions"] if "remaining_sessions" in rec._fields else 0
                    if rem_s == 1:
                        val = "Hard Pitch"
                    elif (tot_s == 5 and rem_s == 3) or (tot_s != 5 and rem_s == 5):
                        val = "Soft Pitch"
                    else:
                        val = ""
                elif c["key"] == "__clinic_name":
                    val = self._resolve_clinic_name(rec, tile)
                else:
                    val = rec[c["key"]] if c["key"] in rec._fields else False
                if hasattr(val, "display_name"):
                    val = val.display_name
                cells.append(self._format_cell(val, c["display_type"]))
            is_done = tile._row_is_done(rec, auto_done_ids, today)
            escalated_to = False
            if not is_done and sla_rules:
                anchor = False
                if tile.is_recurring and tile.anchor_date_field and tile.anchor_date_field in rec._fields:
                    anchor = rec[tile.anchor_date_field]
                if not anchor and "write_date" in rec._fields:
                    anchor = rec.write_date
                if anchor:
                    anchor_dt = fields.Datetime.to_datetime(anchor)
                    age_hours = (now_dt - anchor_dt).total_seconds() / 3600.0
                    for rule in sla_rules:
                        if dept and rule.department_id and rule.department_id.id != dept.id:
                            continue
                        if age_hours >= rule.overdue_after_hours and role_rank.get(user_role, 99) <= role_rank.get(rule.escalate_to_level, 99):
                            escalated_to = rule.escalate_to_level.upper()
            p_status = rec.patient_status if "patient_status" in rec._fields else False
            rows.append(
                {
                    "id": rec.id,
                    "cells": cells,
                    "is_done": is_done,
                    "escalated_to": escalated_to,
                    "patient_status": p_status or "",
                    "patient_status_label": status_labels.get(p_status, p_status) if p_status else "",
                }
            )

        # Exact % Done across all matching ORM records (not just the current page)
        if total and tile.auto_done_domain:
            all_done_dom = base_dom + tile._eval_domain(tile.auto_done_domain, clinic_ids)
            done_cnt = Model.search_count(all_done_dom)
        else:
            done_cnt = sum(1 for x in rows if x["is_done"])
        pct = round((done_cnt / total) * 100) if total else 0
        return {"columns": col_meta, "rows": rows, "total": total, "done_count": done_cnt, "done_pct": pct}

    @api.model
    def get_embedded_tab_rows(self, tab_code, department_code=False, selected_clinic_id=False, limit=80, preview_node_id=False, patient_status="active"):
        scope = self._resolve_user_scope(department_code, selected_clinic_id, preview_node_id)
        clinic_ids = scope["clinic_ids"]
        if tab_code == "patients":
            Model = self.env.get("clinic.patient")
            if Model is None:
                return {"model": "clinic.patient", "columns": [], "rows": [], "total": 0}
            dom = self._apply_clinic_domain(Model, [], clinic_ids)
            dom = self._apply_patient_status_domain(Model, dom, patient_status)
            status_labels, _ = self._patient_status_meta(Model)
            col_defs = [
                ("name", "Full Name", "text"),
                ("enroll_date", "Enroll Date", "date"),
                ("total_sessions", "Enrolled", "number"),
                ("remaining_sessions", "Remaining", "number"),
                ("latest_xray_grade", "X-Ray Grade", "text"),
                ("latest_xray_status", "X-Ray Status", "text"),
            ]
            cols = [{"key": k, "label": lbl, "display_type": dt} for k, lbl, dt in col_defs if k in Model._fields]
            total = Model.search_count(dom)
            recs = Model.search(dom, limit=int(limit))
            rows = [
                {
                    "id": r.id,
                    "cells": [self._format_cell(r[c["key"]], c["display_type"]) for c in cols],
                    "patient_status": (r.patient_status if "patient_status" in r._fields else "") or "",
                    "patient_status_label": status_labels.get(r.patient_status, r.patient_status) if ("patient_status" in r._fields and r.patient_status) else "",
                }
                for r in recs
            ]
            return {"model": "clinic.patient", "columns": cols, "rows": rows, "total": total}

        if tab_code == "my_todo":
            Activity = self.env["mail.activity"].sudo() if scope["preview_node_id"] else self.env["mail.activity"]
            target_uid = (
                scope["user_node"].user_id.id
                if (scope["preview_node_id"] and scope["user_node"].user_id)
                else self.env.uid
            )
            dom = [("user_id", "=", target_uid)]
            dept = scope["active_dept"]
            if dept and dept.todo_models:
                allowed = [m.strip() for m in dept.todo_models.split(",") if m.strip()]
                if allowed:
                    dom.append(("res_model", "in", allowed))
            cols = [
                {"key": "res_name", "label": "Record", "display_type": "text"},
                {"key": "summary", "label": "Task / Summary", "display_type": "text"},
                {"key": "activity_type_id", "label": "Type", "display_type": "text"},
                {"key": "date_deadline", "label": "Due Date", "display_type": "date"},
            ]
            total = Activity.search_count(dom)
            recs = Activity.search(dom, order="date_deadline asc, id desc", limit=int(limit))
            rows = [
                {
                    "id": r.id,
                    "res_model": r.res_model,
                    "res_id": r.res_id,
                    "cells": [
                        self._format_cell(r.res_name, "text"),
                        self._format_cell(r.summary, "text"),
                        self._format_cell(r.activity_type_id.display_name, "text"),
                        self._format_cell(r.date_deadline, "date"),
                    ],
                }
                for r in recs
            ]
            return {"model": "mail.activity", "columns": cols, "rows": rows, "total": total}

        return {"model": False, "columns": [], "rows": [], "total": 0}

    @api.model
    def open_tile_row_action(self, tile_id, res_id):
        tile = self.browse(int(tile_id))
        if not tile.exists() or not tile.res_model or not res_id:
            return False

        Model = self.env.get(tile.res_model)
        if Model is None:
            return False
        rec = Model.browse(int(res_id))
        if not rec.exists():
            return False

        dept_code = (
            getattr(tile, "rule_evidence_dept_value", False)
            or (tile.department_ids[:1].code if tile.department_ids else False)
        )

        # Unwrap workspace.rule.match to its linked patient for row actions
        target = rec
        if tile.res_model == "workspace.rule.match" and getattr(rec, "patient_id", False):
            target = rec.patient_id

        if tile.row_action_method:
            ctx_target = target.with_context(workspace_department_code=dept_code) if dept_code else target
            method = getattr(ctx_target, tile.row_action_method, None)
            if callable(method):
                action = method()
                if isinstance(action, dict):
                    if action.get("type") == "ir.actions.act_window":
                        action["target"] = "new" if tile.force_modal else "current"
                    return action

        action = {
            "type": "ir.actions.act_window",
            "name": rec.display_name,
            "res_model": tile.res_model,
            "res_id": rec.id,
            "views": [[False, "form"]],
            "view_mode": "form",
            "target": "current",
        }
        if dept_code:
            action["context"] = {"workspace_department_code": dept_code}
        return action



    def _get_dept_user_map(self, dept_id=False):
        dom = [("active", "=", True)]
        if dept_id:
            dom.append(("department_id", "=", dept_id))
        nodes = self.env["workspace.org.node"].search(dom, order="role_rank desc, id")
        return {
            "user_ids": set(nodes.mapped("user_id.id")),
            "partner_ids": set(nodes.mapped("user_id.partner_id.id")),
            "nodes": nodes,
        }

    def _resolve_owner_detail(self, rec, tile=False, clinic_name=False, dept_id=False, dept_map=None):
        """Priority: manual transfer -> dept log last touch -> dept chatter -> clinic org node."""
        Assignment = self.env.get("workspace.task.assignment")
        if Assignment is not None and tile:
            existing = Assignment.sudo().search([
                ("tile_id", "=", tile.id),
                ("res_model", "=", rec._name),
                ("res_id", "=", rec.id),
                ("active", "=", True),
            ], limit=1)
            if existing and existing.assignment_source == "manual_transfer" and existing.owner_id:
                return existing.owner_id, f"{existing.owner_id.display_name} (Transferred)", "manual_transfer"

        if dept_map is None:
            dept_map = self._get_dept_user_map(dept_id)
        user_ids = dept_map["user_ids"]
        partner_ids = dept_map["partner_ids"]

        # 1. Last touch in configured department log model
        if tile and tile.owner_log_model and tile.owner_log_model in self.env and user_ids:
            Log = self.env[tile.owner_log_model].sudo()
            link_f = tile.owner_link_field or "patient_id"
            user_f = tile.owner_user_field or "create_uid"
            if rec._name == tile.owner_log_model and user_f in rec._fields and rec[user_f]:
                u = rec[user_f]
                if u.id in user_ids:
                    return u, f"{u.display_name} (Last touch)", "last_touch"
            elif link_f in Log._fields and user_f in Log._fields:
                target_id = rec[link_f].id if (link_f in rec._fields and rec[link_f]) else rec.id
                log = Log.search(
                    [(link_f, "=", target_id), (user_f, "in", list(user_ids))],
                    order="id desc",
                    limit=1,
                )
                if log and log[user_f]:
                    u = log[user_f]
                    return u, f"{u.display_name} (Last touch)", "last_touch"

        # 2. Last chatter comment or write_uid on target (or underlying source for rule matches)
        target_model = rec._name
        target_id = rec.id
        if rec._name == "workspace.rule.match" and rec.res_model and rec.res_id:
            target_model = rec.res_model
            target_id = rec.res_id
            Src = self.env.get(target_model)
            if Src is not None and user_ids:
                src_rec = Src.sudo().browse(target_id).exists()
                if src_rec and "write_uid" in src_rec._fields and src_rec.write_uid.id in user_ids:
                    u = src_rec.write_uid
                    return u, f"{u.display_name} (Last touch)", "last_touch"

        if partner_ids:
            msg = self.env["mail.message"].sudo().search([
                ("model", "=", target_model),
                ("res_id", "=", target_id),
                ("message_type", "in", ("comment", "email")),
                ("author_id", "in", list(partner_ids)),
            ], order="id desc", limit=1)
            if msg and msg.author_id:
                u = self.env["res.users"].sudo().search([("partner_id", "=", msg.author_id.id)], limit=1)
                if u:
                    return u, f"{u.display_name} (Chatter)", "chatter"

        if user_ids and "write_uid" in rec._fields and rec.write_uid.id in user_ids:
            u = rec.write_uid
            return u, f"{u.display_name} (Last touch)", "last_touch"

        # 3. Clinic org-node default owner (supports comma-separated clinic_code and res.users.clinic_ids)
        if clinic_name:
            rec_clinic = rec.clinic_id if ("clinic_id" in rec._fields and rec.clinic_id) else (
                rec.base_clinic_id if ("base_clinic_id" in rec._fields and rec.base_clinic_id) else False
            )
            rec_cid = rec_clinic.id if rec_clinic else False
            _LEADER_ROLES = {"head", "dh", "rm", "cm", "gm"}
            for node in dept_map["nodes"]:
                if not node.user_id or node.role_level in _LEADER_ROLES:
                    continue
                codes = [x.strip() for x in (node.clinic_code or "").split(",") if x.strip()]
                if (clinic_name in codes) or (rec_cid and "clinic_ids" in node.user_id._fields and rec_cid in node.user_id.clinic_ids.ids):
                    return node.user_id, f"{node.user_id.name} ({node.role_level.upper()})", "org_default"

        return self.env["res.users"], "Unassigned", "org_default"

    def _resolve_owner_name(self, rec, clinic_name=False, dept_id=False, tile=False, dept_map=None):
        _, label, _ = self._resolve_owner_detail(rec, tile=tile, clinic_name=clinic_name, dept_id=dept_id, dept_map=dept_map)
        return label

    @api.model
    def get_executive_accountability(
        self, department_code=False, selected_clinic_id=False, preview_node_id=False, patient_status="active"
    ):
        scope = self._resolve_user_scope(department_code, selected_clinic_id, preview_node_id)
        dept = scope["active_dept"]
        clinic_ids = scope["clinic_ids"]
        Clinic = self.env.get("clinic.clinic")
        if Clinic is None or not clinic_ids:
            return {"tiles": [], "clinics": [], "user_summary": [], "overall_pct": 0}

        clinics = Clinic.sudo().browse(clinic_ids).sorted("name")
        tile_dom = [("active", "=", True), ("source_type", "=", "domain")]
        if dept:
            tile_dom.append(("department_ids", "in", [dept.id]))
        tiles = self.search(tile_dom, order="sequence, id")

        today = fields.Date.today()
        now_dt = fields.Datetime.now()
        sla_rules = self.env["workspace.sla.rule"].search([("active", "=", True)], order="overdue_after_hours asc")
        sla_by_tile = {
            t.id: min((r.overdue_after_hours for r in sla_rules if not r.tile_id or r.tile_id.id == t.id), default=48)
            for t in tiles
        }

        tile_meta = [{"id": t.id, "name": t.name} for t in tiles]
        dept_map = self._get_dept_user_map(dept.id if dept else False)
        # PHASE 28: READ_GROUP FAST COUNT
        counts_by_tile = {}
        for tile in tiles:
            Model = self.env.get(tile.res_model)
            # PHASE 29: BATCH OWNER & FALLBACK CLINIC FIELD
            cf = (tile.clinic_field_path or "").strip()
            if Model is not None and not cf:
                for cand in ("clinic_id", "base_clinic_id"):
                    if cand in Model._fields and Model._fields[cand].type == "many2one":
                        cf = cand
                        break
            if Model is None or not cf or "." in cf or cf not in Model._fields or Model._fields[cf].type != "many2one":
                continue
            g_dom = self._apply_clinic_domain(Model, tile._eval_domain(tile.domain, clinic_ids), clinic_ids)
            g_dom = self._apply_patient_status_domain(Model, g_dom, patient_status)
            tot_map = {rec.id: cnt for rec, cnt in Model._read_group(g_dom, [cf], ["__count"]) if rec}
            done_map = {}
            if tot_map and tile.auto_done_domain:
                d_dom = g_dom + tile._eval_domain(tile.auto_done_domain, clinic_ids)
                done_map = {rec.id: cnt for rec, cnt in Model._read_group(d_dom, [cf], ["__count"]) if rec}
            # Same-day (IST) completions for rule tiles: archived today -> count toward Done Today
            if tile.res_model == "workspace.rule.match" and Model is not None:
                from datetime import datetime, time, timedelta
                ist_now = now_dt + timedelta(hours=5, minutes=30)
                ist_day_start_utc = datetime.combine(ist_now.date(), time.min) - timedelta(hours=5, minutes=30)
                rd_dom = [
                    ("tile_id", "=", tile.id),
                    ("active", "=", False),
                    ("last_synced", ">=", fields.Datetime.to_string(ist_day_start_utc)),
                    ("clinic_id", "in", clinic_ids),
                ]
                for rec, cnt in Model.sudo().with_context(active_test=False)._read_group(rd_dom, ["clinic_id"], ["__count"]):
                    if rec:
                        done_map[rec.id] = done_map.get(rec.id, 0) + cnt
                        tot_map[rec.id] = tot_map.get(rec.id, 0) + cnt
            # PHASE 30: BATCH SAMPLE RECS PER TILE
            samples_by_cl = {}
            tile_done_ids = set()
            tile_owner_cache = {}
            pending_cids = [cid for cid, tot in tot_map.items() if tot - done_map.get(cid, 0) > 0]
            if pending_cids:
                all_recs = Model.search(g_dom)
                kept_ids = []
                for r in all_recs:
                    cl_val = r[cf]
                    if not cl_val:
                        continue
                    bucket = samples_by_cl.setdefault(cl_val.id, [])
                    if len(bucket) < 60:
                        bucket.append(r)
                        kept_ids.append(r.id)
                if kept_ids and tile.auto_done_domain:
                    tile_done_ids = set(
                        Model.search(
                            [("id", "in", kept_ids)] + tile._eval_domain(tile.auto_done_domain, pending_cids)
                        ).ids
                    )
                if kept_ids:
                    s_model = Model._name
                    Assign = self.env.get("workspace.task.assignment")
                    if Assign is not None:
                        for a in Assign.sudo().search([
                            ("tile_id", "=", tile.id),
                            ("res_model", "=", s_model),
                            ("res_id", "in", kept_ids),
                            ("active", "=", True),
                            ("assignment_source", "=", "manual_transfer"),
                            ("owner_id", "!=", False),
                        ]):
                            tile_owner_cache[a.res_id] = f"{a.owner_id.display_name} (Transferred)"
                    missing_ids = [i for i in kept_ids if i not in tile_owner_cache]
                    if missing_ids and dept_map.get("partner_ids"):
                        msgs = self.env["mail.message"].sudo().search([
                            ("model", "=", s_model),
                            ("res_id", "in", missing_ids),
                            ("message_type", "in", ("comment", "email")),
                            ("author_id", "in", list(dept_map["partner_ids"])),
                        ], order="id desc")
                        for m in msgs:
                            if m.res_id not in tile_owner_cache and m.author_id:
                                tile_owner_cache[m.res_id] = f"{m.author_id.display_name} (Chatter)"
            counts_by_tile[tile.id] = {
                "total": tot_map,
                "done": done_map,
                "samples": samples_by_cl,
                "done_ids": tile_done_ids,
                "owner_cache": tile_owner_cache,
            }

        clinic_rows = []
        user_misses = {}
        grand_total = 0
        grand_done = 0

        for cl in clinics:
            cells = []
            cl_total = 0
            cl_done = 0
            cl_overdue = 0
            # PHASE 31: ZERO FALLBACK OWNER
            cl_owners = {}
            _LEADER_ROLES = {"head", "dh", "rm", "cm", "gm"}
            _cl_node = (
                dept_map["nodes"].filtered(
                    lambda n: n.role_level not in _LEADER_ROLES and (
                        cl.name in [x.strip() for x in (n.clinic_code or "").split(",") if x.strip()]
                        or (n.user_id and "clinic_ids" in n.user_id._fields and cl.id in n.user_id.clinic_ids.ids)
                    )
                )[:1]
                if dept_map.get("nodes")
                else False
            )
            clinic_fallback_owner = (
                (_cl_node.user_id.display_name if _cl_node.user_id else _cl_node.name)
                if _cl_node
                else "Unassigned"
            )

            for tile in tiles:
                Model = self.env.get(tile.res_model)
                if Model is None:
                    cells.append({"tile_id": tile.id, "total": 0, "done": 0, "pending": 0, "overdue": 0, "pct": 0, "has_tasks": False})
                    continue

                base_dom = self._apply_clinic_domain(Model, tile._eval_domain(tile.domain, [cl.id]), [cl.id])
                base_dom = self._apply_patient_status_domain(Model, base_dom, patient_status)
                t_counts = counts_by_tile.get(tile.id)
                if t_counts is not None:
                    total = t_counts["total"].get(cl.id, 0)
                    done = t_counts["done"].get(cl.id, 0) if total else 0
                else:
                    total = Model.search_count(base_dom)
                    done = Model.search_count(base_dom + tile._eval_domain(tile.auto_done_domain, [cl.id])) if (total and tile.auto_done_domain) else 0
                pending = max(0, total - done)

                # Sample up to 60 records per clinic/tile (pre-batched once per tile in Phase 30)
                overdue = 0
                if pending:
                    if t_counts is not None:
                        sample_recs = t_counts["samples"].get(cl.id, [])
                        done_ids = t_counts["done_ids"]
                        owner_cache = t_counts["owner_cache"]
                    else:
                        sample_recs = Model.search(list(base_dom), limit=60)
                        done_ids = (
                            set(Model.search([("id", "in", sample_recs.ids)] + tile._eval_domain(tile.auto_done_domain, [cl.id])).ids)
                            if (sample_recs and tile.auto_done_domain) else set()
                        )
                        owner_cache = {}
                    threshold = sla_by_tile.get(tile.id, 48)
                    for rec in sample_recs:
                        if tile._row_is_done(rec, done_ids, today):
                            continue
                        anchor = (
                            rec[tile.anchor_date_field]
                            if (tile.is_recurring and tile.anchor_date_field and tile.anchor_date_field in rec._fields)
                            else (rec.write_date if "write_date" in rec._fields else False)
                        )
                        is_overdue = False
                        if anchor:
                            age_h = (now_dt - fields.Datetime.to_datetime(anchor)).total_seconds() / 3600.0
                            if age_h >= threshold:
                                is_overdue = True
                                overdue += 1
                        owner = owner_cache.get(rec.id) or (clinic_fallback_owner if t_counts is not None else self._resolve_owner_name(rec, cl.name, dept.id if dept else False, tile=tile, dept_map=dept_map))
                        stat = user_misses.setdefault(owner, {"owner": owner, "pending": 0, "overdue": 0, "clinics": set()})
                        stat["pending"] += 1
                        if is_overdue:
                            stat["overdue"] += 1
                        stat["clinics"].add(cl.name)

                        c_stat = cl_owners.setdefault(owner, {"owner": owner, "pending": 0, "overdue": 0, "tasks": {}})
                        c_stat["pending"] += 1
                        if is_overdue:
                            c_stat["overdue"] += 1
                        c_stat["tasks"][tile.name] = c_stat["tasks"].get(tile.name, 0) + 1

                pct = round((done / total) * 100) if total else 0
                cl_total += total
                cl_done += done
                cl_overdue += overdue
                cells.append({
                    "tile_id": tile.id,
                    "total": total,
                    "done": done,
                    "pending": pending,
                    "overdue": overdue,
                    "pct": pct,
                    "has_tasks": total > 0,
                })

            cl_pct = round((cl_done / cl_total) * 100) if cl_total else 0
            grand_total += cl_total
            grand_done += cl_done
            owners_list = sorted(
                [
                    {
                        "owner": o["owner"],
                        "pending": o["pending"],
                        "overdue": o["overdue"],
                        "tasks_label": ", ".join(f"{k}: {v}" for k, v in o["tasks"].items()),
                    }
                    for o in cl_owners.values()
                ],
                key=lambda x: (-x["overdue"], -x["pending"], x["owner"]),
            )
            clinic_rows.append({
                "clinic_id": cl.id,
                "clinic_name": cl.display_name_for_tile or cl.name,
                "total": cl_total,
                "done": cl_done,
                "pending": max(0, cl_total - cl_done),
                "overdue": cl_overdue,
                "pct": cl_pct,
                "has_tasks": cl_total > 0,
                "owners": owners_list[:4],
                "cells": cells,
            })

        # Worst-performing clinics first for executive focus
        clinic_rows.sort(key=lambda r: (0 if r["has_tasks"] else 1, -r["overdue"], r["pct"], -r["pending"], r["clinic_name"]))
        user_summary = sorted(
            [
                {
                    "owner": u["owner"],
                    "pending": u["pending"],
                    "overdue": u["overdue"],
                    "clinic_count": len(u["clinics"]),
                }
                for u in user_misses.values()
            ],
            key=lambda x: (-x["overdue"], -x["pending"], x["owner"]),
        )[:12]

        total_pending = sum(r["pending"] for r in clinic_rows)
        total_overdue = sum(r["overdue"] for r in clinic_rows)
        return {
            "tiles": tile_meta,
            "clinics": clinic_rows,
            "user_summary": user_summary,
            "overall_pct": round((grand_done / grand_total) * 100) if grand_total else 0,
            "summary": {
                "clinic_count": len(clinic_rows),
                "total_tasks": grand_total,
                "total_pending": total_pending,
                "total_overdue": total_overdue,
            },
        }

    @api.model
    def get_accountability_drilldown(
        self, clinic_id, tile_id, department_code=False, preview_node_id=False, patient_status="active", limit=60
    ):
        scope = self._resolve_user_scope(department_code, clinic_id, preview_node_id)
        dept = scope["active_dept"]
        tile = self.browse(int(tile_id))
        Clinic = self.env.get("clinic.clinic")
        clinic = Clinic.sudo().browse(int(clinic_id)) if Clinic is not None and clinic_id else False
        if not tile.exists() or not clinic or not clinic.exists():
            return {"title": "Details", "rows": [], "user_breakdown": []}

        Model = self.env.get(tile.res_model)
        if Model is None:
            return {"title": tile.name, "rows": [], "user_breakdown": []}

        base_dom = self._apply_clinic_domain(Model, tile._eval_domain(tile.domain, [clinic.id]), [clinic.id])
        base_dom = self._apply_patient_status_domain(Model, base_dom, patient_status)
        recs = Model.search(base_dom, limit=int(limit))
        done_ids = set()
        if tile.auto_done_domain:
            done_ids = set(Model.search(base_dom + tile._eval_domain(tile.auto_done_domain, [clinic.id])).ids)

        today = fields.Date.today()
        now_dt = fields.Datetime.now()
        sla_rules = self.env["workspace.sla.rule"].search(
            [("active", "=", True), "|", ("tile_id", "=", tile.id), ("tile_id", "=", False)],
            order="overdue_after_hours asc",
        )

        rows = []
        by_owner = {}
        for rec in recs:
            is_done = tile._row_is_done(rec, done_ids, today)
            owner = self._resolve_owner_name(rec, clinic.name, dept.id if dept else False, tile=tile)
            anchor = (
                rec[tile.anchor_date_field]
                if (tile.is_recurring and tile.anchor_date_field and tile.anchor_date_field in rec._fields)
                else (rec.write_date if "write_date" in rec._fields else False)
            )
            age_hours = (
                round((now_dt - fields.Datetime.to_datetime(anchor)).total_seconds() / 3600.0)
                if anchor
                else 0
            )
            escalated_to = False
            if not is_done and sla_rules:
                for r in sla_rules:
                    if age_hours >= r.overdue_after_hours:
                        escalated_to = r.escalate_to_level.upper()

            if not is_done:
                b = by_owner.setdefault(owner, {"owner": owner, "pending": 0, "overdue": 0})
                b["pending"] += 1
                if escalated_to:
                    b["overdue"] += 1

            age_label = f"{age_hours // 24}d {age_hours % 24}h" if age_hours >= 24 else f"{age_hours}h"
            rows.append({
                "id": rec.id,
                "name": rec.display_name,
                "owner": owner,
                "is_done": is_done,
                "age_label": age_label if not is_done else "—",
                "escalated_to": escalated_to or "",
            })

        rows.sort(key=lambda r: (r["is_done"], not bool(r["escalated_to"]), r["owner"], r["name"]))
        breakdown = sorted(by_owner.values(), key=lambda x: (-x["overdue"], -x["pending"], x["owner"]))
        return {
            "title": f"{clinic.name} · {tile.name}",
            "tile_id": tile.id,
            "clinic_id": clinic.id,
            "rows": rows,
            "user_breakdown": breakdown,
        }



    def _can_transfer_tasks(self, preview_node_id=False):
        if self.env.user.has_group("my_workspace.group_my_workspace_admin"):
            return True
        Node = self.env["workspace.org.node"]
        nodes = Node.browse(int(preview_node_id)) if preview_node_id else Node.search([("user_id", "=", self.env.uid), ("active", "=", True)])
        return any(n.role_level in ("head", "dh", "rm", "cm", "gm") for n in nodes)

    @api.model
    def get_transfer_candidates(self, department_code=False):
        Dept = self.env["workspace.department"]
        Node = self.env["workspace.org.node"]
        dom = [("active", "=", True), ("user_id", "!=", False)]
        if department_code:
            dept = Dept.search([("code", "=", department_code)], limit=1)
            if dept:
                dom.append(("department_id", "=", dept.id))
        nodes = Node.search(dom, order="role_rank desc, name")
        seen = set()
        out = []
        for n in nodes:
            if n.user_id.id in seen:
                continue
            seen.add(n.user_id.id)
            out.append({
                "id": n.user_id.id,
                "label": f"{n.user_id.name} ({n.role_level.upper()})",
            })
        return out

    @api.model
    def transfer_task_owner(self, tile_id, res_id, new_user_id, note="", preview_node_id=False):
        if not self._can_transfer_tasks(preview_node_id):
            return {"ok": False, "error": "Only leadership roles can transfer tasks."}
        tile = self.browse(int(tile_id))
        new_user = self.env["res.users"].sudo().browse(int(new_user_id))
        if not tile.exists() or not new_user.exists() or not res_id:
            return {"ok": False, "error": "Invalid tile, record, or target user."}

        Assignment = self.env["workspace.task.assignment"].sudo()
        rec_id = int(res_id)
        existing = Assignment.search([
            ("tile_id", "=", tile.id),
            ("res_model", "=", tile.res_model),
            ("res_id", "=", rec_id),
        ], limit=1)

        prev_owner_id = existing.owner_id.id if existing and existing.owner_id else False
        vals = {
            "owner_id": new_user.id,
            "previous_owner_id": prev_owner_id,
            "assignment_source": "manual_transfer",
            "transferred_by_id": self.env.uid,
            "transferred_at": fields.Datetime.now(),
            "transfer_note": note or "",
            "active": True,
        }
        if existing:
            existing.write(vals)
            assignment = existing
        else:
            vals.update({
                "tile_id": tile.id,
                "res_model": tile.res_model,
                "res_id": rec_id,
            })
            assignment = Assignment.create(vals)

        # Keep linked mail.activity in sync so the task moves to the new user's My To-Do
        if assignment.activity_id and assignment.activity_id.exists():
            assignment.activity_id.sudo().write({"user_id": new_user.id})
        else:
            act = self.env["mail.activity"].sudo().search([
                ("res_model", "=", tile.res_model),
                ("res_id", "=", rec_id),
                ("summary", "ilike", f"[WS:{tile.name}]"),
            ], limit=1)
            if act:
                act.write({"user_id": new_user.id})
                assignment.activity_id = act.id

        return {"ok": True, "owner": f"{new_user.display_name} (Transferred)"}

    def _resolve_clinic_name(self, rec, tile=False):
        """Resolve clinic display name via tile.clinic_field_path or standard fallbacks,
        preferring clinic.clinic.display_name_for_tile for shorter tile labels.
        """
        def _fmt(clinic):
            if "display_name_for_tile" in clinic._fields and clinic.display_name_for_tile:
                return clinic.display_name_for_tile
            return clinic.display_name

        if tile and tile.clinic_field_path:
            val = rec
            for part in tile.clinic_field_path.split("."):
                part = part.strip()
                if not part or not val or part not in val._fields:
                    val = False
                    break
                val = val[part]
            if val:
                return _fmt(val)

        if "base_clinic_id" in rec._fields and rec.base_clinic_id:
            return _fmt(rec.base_clinic_id)
        if "clinic_id" in rec._fields and rec.clinic_id:
            return _fmt(rec.clinic_id)
        if "patient_id" in rec._fields and rec.patient_id:
            pat = rec.patient_id
            if "base_clinic_id" in pat._fields and pat.base_clinic_id:
                return _fmt(pat.base_clinic_id)
            if "clinic_id" in pat._fields and pat.clinic_id:
                return _fmt(pat.clinic_id)
        return False

    def action_dry_run_sync(self):
        """Button on workspace.tile form to preview last-touch assignments without DB writes."""
        self.ensure_one()
        res = self.sync_auto_assignments(
            tile_id=self.id,
            limit_per_tile=100,
            dry_run=True,
            skip_if_any_open_activity=True,
        )
        msg = (
            f"Dry run for '{self.name}': "
            f"{res.get('created', 0)} would create, "
            f"{res.get('updated', 0)} would update, "
            f"{res.get('activities_created', 0)} new To-Dos, "
            f"{res.get('skipped_existing_activity', 0)} skipped (open activity), "
            f"{res.get('skipped_no_owner', 0)} skipped (no owner)."
        )
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Auto-Assign Dry Run",
                "message": msg,
                "type": "info",
                "sticky": True,
            },
        }

    @api.model
    def _get_user_hr_workspace_dept(self, user=None):
        """Resolve the user's workspace.department from hr.employee.department_id."""
        user = user or self.env.user
        Emp = self.env["hr.employee"].sudo()
        Dept = self.env["workspace.department"].sudo()
        emp = Emp.search([("user_id", "=", user.id), ("active", "=", True)], limit=1)
        if emp and emp.department_id:
            wdept = Dept.search([
                ("hr_department_id", "=", emp.department_id.id),
                ("active", "=", True),
            ], limit=1)
            if wdept:
                return wdept
        # Fallback to org node department if employee record is not linked yet
        node = self.env["workspace.org.node"].sudo().search([
            ("user_id", "=", user.id),
            ("active", "=", True),
        ], limit=1)
        return node.department_id if node and node.department_id else Dept.browse()

    @api.model
    def sync_auto_assignments(
        self,
        tile_id=False,
        limit_per_tile=100,
        dry_run=False,
        skip_if_any_open_activity=True,
    ):
        """Resolve last-touch owners & optionally create mail.activity To-Dos.

        Args:
            tile_id: limit sync to a single workspace.tile ID.
            limit_per_tile: max pending records inspected per tile.
            dry_run: when True, performs zero DB writes and returns a preview.
            skip_if_any_open_activity: when True, skips creating a new mail.activity
                if the target record already has any open mail.activity.
        """
        dom = [("active", "=", True), ("source_type", "=", "domain"), ("auto_create_activity", "=", True)]
        if tile_id:
            dom = [("id", "=", int(tile_id))]
        tiles = self.search(dom)

        Assignment = self.env["workspace.task.assignment"].sudo()
        Activity = self.env["mail.activity"].sudo()
        todo_type = self.env.ref("mail.mail_activity_data_todo", raise_if_not_found=False)
        today = fields.Date.today()

        stats = {
            "dry_run": bool(dry_run),
            "created": 0,
            "updated": 0,
            "activities_created": 0,
            "skipped_existing_activity": 0,
            "skipped_manual_transfer": 0,
            "skipped_no_owner": 0,
            "preview": [],
        }

        for tile in tiles:
            Model = self.env.get(tile.res_model)
            if Model is None:
                continue
            ir_model = self.env["ir.model"].sudo()._get(tile.res_model)
            dept_id = tile.department_ids[:1].id if tile.department_ids else False
            dept_map = self._get_dept_user_map(dept_id)
            base_dom = tile._eval_domain(tile.domain, [])
            recs = Model.sudo().search(base_dom, limit=int(limit_per_tile))
            done_ids = (
                set(Model.sudo().search(base_dom + tile._eval_domain(tile.auto_done_domain, [])).ids)
                if tile.auto_done_domain
                else set()
            )

            for rec in recs:
                if tile._row_is_done(rec, done_ids, today):
                    continue

                clinic_name = self._resolve_clinic_name(rec, tile=tile)

                owner, _, src = self._resolve_owner_detail(
                    rec,
                    tile=tile,
                    clinic_name=clinic_name,
                    dept_id=dept_id,
                    dept_map=dept_map,
                )
                if not owner:
                    stats["skipped_no_owner"] += 1
                    continue

                assign = Assignment.search([
                    ("tile_id", "=", tile.id),
                    ("res_model", "=", tile.res_model),
                    ("res_id", "=", rec.id),
                ], limit=1)

                action_taken = "unchanged"
                if assign:
                    if assign.assignment_source == "manual_transfer":
                        stats["skipped_manual_transfer"] += 1
                        action_taken = "skip_manual_transfer"
                    elif assign.owner_id.id != owner.id:
                        if not dry_run:
                            assign.write({"owner_id": owner.id, "assignment_source": src})
                            if assign.activity_id and assign.activity_id.exists():
                                assign.activity_id.write({"user_id": owner.id})
                        stats["updated"] += 1
                        action_taken = "would_update" if dry_run else "updated"
                else:
                    if not dry_run:
                        assign = Assignment.create({
                            "tile_id": tile.id,
                            "res_model": tile.res_model,
                            "res_id": rec.id,
                            "owner_id": owner.id,
                            "assignment_source": src,
                        })
                    stats["created"] += 1
                    action_taken = "would_create" if dry_run else "created"

                # Activity creation with duplicate guard
                has_linked_activity = bool(assign and assign.activity_id and assign.activity_id.exists())
                if tile.auto_create_activity and todo_type and ir_model and not has_linked_activity:
                    if skip_if_any_open_activity:
                        existing_act = Activity.search([
                            ("res_model_id", "=", ir_model.id),
                            ("res_id", "=", rec.id),
                        ], limit=1)
                    else:
                        summary = f"[WS:{tile.name}] {rec.display_name}"
                        existing_act = Activity.search([
                            ("res_model_id", "=", ir_model.id),
                            ("res_id", "=", rec.id),
                            ("summary", "=", summary),
                        ], limit=1)

                    if existing_act:
                        stats["skipped_existing_activity"] += 1
                        if len(stats["preview"]) < 25:
                            stats["preview"].append({
                                "tile": tile.name,
                                "record": rec.display_name,
                                "owner": owner.display_name,
                                "source": src,
                                "action": action_taken,
                                "activity": f"skipped (existing: {existing_act.summary or existing_act.activity_type_id.name})",
                            })
                        continue

                    summary = f"[WS:{tile.name}] {rec.display_name}"
                    if not dry_run:
                        act = Activity.create({
                            "res_model_id": ir_model.id,
                            "res_id": rec.id,
                            "user_id": assign.owner_id.id,
                            "activity_type_id": todo_type.id,
                            "summary": summary,
                            "date_deadline": today,
                        })
                        assign.activity_id = act.id
                    stats["activities_created"] += 1
                    if len(stats["preview"]) < 25:
                        stats["preview"].append({
                            "tile": tile.name,
                            "record": rec.display_name,
                            "owner": owner.display_name,
                            "source": src,
                            "action": action_taken,
                            "activity": "would_create" if dry_run else "created",
                        })
                elif len(stats["preview"]) < 25 and action_taken != "unchanged":
                    stats["preview"].append({
                        "tile": tile.name,
                        "record": rec.display_name,
                        "owner": owner.display_name,
                        "source": src,
                        "action": action_taken,
                        "activity": "linked" if has_linked_activity else "disabled",
                    })

        return stats

class WorkspaceTileColumn(models.Model):
    _name = "workspace.tile.column"
    _description = "Workspace Tile Drill-Down Column"
    _order = "tile_id, sequence, id"

    tile_id = fields.Many2one("workspace.tile", required=True, ondelete="cascade", index=True)
    sequence = fields.Integer(default=10)
    label = fields.Char(required=True)
    field_name = fields.Char(string="ORM Field / SQL Column", required=True)
    display_type = fields.Selection(
        [("text", "Text"), ("number", "Number"), ("currency", "Currency (INR)"), ("date", "Date"), ("badge", "Badge")],
        default="text",
        required=True,
    )
    department_ids = fields.Many2many(
        "workspace.department",
        string="Only For Departments",
        help="Leave blank to show in all departments using this tile",
    )


class WorkspaceSlaRule(models.Model):
    _name = "workspace.sla.rule"
    _description = "Dynamic Workspace SLA & Escalation Rule"
    _order = "overdue_after_hours, id"

    name = fields.Char(required=True)
    tile_id = fields.Many2one("workspace.tile", ondelete="cascade", index=True, help="Blank = global default")
    department_id = fields.Many2one("workspace.department", ondelete="cascade", index=True)
    clinic_code = fields.Char(help="Optional clinic override")
    escalate_to_level = fields.Selection(
        [
            ("gm", "Group Manager (GM)"),
            ("cm", "Cluster Manager (CM)"),
            ("rm", "Regional Manager (RM)"),
            ("dh", "Divisional Head"),
            ("head", "Head"),
        ],
        required=True,
    )
    overdue_after_hours = fields.Integer(required=True, default=24)
    active = fields.Boolean(default=True)


class WorkspaceAccessRule(models.Model):
    _name = "workspace.access.rule"
    _description = "Automatic Department & Designation Access Rule"
    _order = "role_level, id"

    name = fields.Char(required=True)
    department_id = fields.Many2one("workspace.department", required=True, ondelete="cascade")
    role_level = fields.Selection(
        [
            ("head", "Head"),
            ("dh", "Divisional Head"),
            ("rm", "Regional Manager (RM)"),
            ("cm", "Cluster Manager (CM)"),
            ("gm", "Group Manager (GM)"),
            ("bm", "Branch / Clinic Manager (BM)"),
            ("cs", "Consulting Specialist (CS)"),
            ("rs", "Regeneration Specialist (RS)"),
            ("admin", "Admin / Receptionist"),
            ("dept_lead", "Department Lead / Member"),
        ],
        required=True,
    )
    can_edit_tiles = fields.Boolean(string="Can Edit Non-SQL Tiles", default=False)
    group_ids = fields.Many2many("res.groups", string="Auto-Assigned Odoo Groups")
    active = fields.Boolean(default=True)

    @api.model
    def apply_rules_for_nodes(self, nodes):
        rules = self.search([("active", "=", True)])
        by_key = {(r.department_id.id, r.role_level): r for r in rules}
        for node in nodes:
            rule = by_key.get((node.department_id.id, node.role_level))
            if rule and rule.group_ids and node.user_id:
                node.user_id.sudo().write({"groups_id": [(4, g.id) for g in rule.group_ids]})


class WorkspaceTaskAssignment(models.Model):
    _name = "workspace.task.assignment"
    _description = "Workspace Last-Touch Assignment & Transfer Ledger"
    _order = "write_date desc, id desc"

    tile_id = fields.Many2one("workspace.tile", required=True, ondelete="cascade", index=True)
    res_model = fields.Char(required=True, index=True)
    res_id = fields.Integer(required=True, index=True)
    owner_id = fields.Many2one("res.users", required=True, index=True)
    previous_owner_id = fields.Many2one("res.users")
    assignment_source = fields.Selection(
        [
            ("manual_transfer", "Manual Transfer"),
            ("last_touch", "Last Touch (Dept Log)"),
            ("chatter", "Last Touch (Chatter)"),
            ("org_default", "Clinic Org Default"),
        ],
        default="org_default",
        required=True,
    )
    transferred_by_id = fields.Many2one("res.users")
    transferred_at = fields.Datetime()
    transfer_note = fields.Char()
    activity_id = fields.Many2one("mail.activity", ondelete="set null")
    active = fields.Boolean(default=True)

# === PHASE 26: AUTO-COMPLETE & TRACKING ===


class WorkspaceTaskAssignmentTracking(models.Model):
    _inherit = "workspace.task.assignment"

    completed_at = fields.Datetime(string="Completed At", readonly=True, index=True)
    completion_source = fields.Selection(
        [("auto", "Auto (Condition Met)"), ("manual", "Manual")],
        string="Completion Source",
        readonly=True,
    )
    completed_by = fields.Many2one("res.users", string="Completed By", readonly=True)
    turnaround_hours = fields.Float(
        string="Turnaround (hrs)",
        compute="_compute_turnaround_hours",
        store=True,
    )

    @api.depends("create_date", "completed_at")
    def _compute_turnaround_hours(self):
        for rec in self:
            if rec.create_date and rec.completed_at:
                rec.turnaround_hours = round((rec.completed_at - rec.create_date).total_seconds() / 3600.0, 2)
            else:
                rec.turnaround_hours = 0.0

    @api.model
    def cron_auto_complete_tasks(self):
        """Auto-mark open assignments done when their linked record matches tile.auto_done_domain."""
        now = fields.Datetime.now()
        # Support whichever state/status field name exists on workspace.task.assignment
        state_field = "state" if "state" in self._fields else ("status" if "status" in self._fields else None)
        res_id_field = "res_id" if "res_id" in self._fields else ("record_id" if "record_id" in self._fields else None)
        if not state_field or not res_id_field:
            return 0

        open_tasks = self.sudo().search([(state_field, "in", ("open", "pending", "in_progress", "assigned"))])
        done_count = 0
        for task in open_tasks:
            tile = task.tile_id
            if not tile or not getattr(tile, "auto_done_domain", False):
                continue
            model_name = (
                getattr(tile, "model_name", False)
                or getattr(tile, "res_model", False)
                or getattr(tile, "source_model", False)
                or (getattr(task, "res_model", False))
            )
            rid = getattr(task, res_id_field, False)
            if not model_name or not rid or model_name not in self.env:
                continue
            try:
                domain = _ws_safe_eval(tile.auto_done_domain) or []
            except Exception:
                continue
            if not isinstance(domain, list):
                continue

            matched = self.env[model_name].sudo().search_count([("id", "=", int(rid))] + domain)
            if matched:
                vals = {
                    state_field: "done",
                    "completed_at": now,
                    "completion_source": "auto",
                }
                task.write(vals)
                if "activity_id" in task._fields and task.activity_id:
                    task.activity_id.sudo().action_feedback(feedback="Auto-completed: condition met.")
                done_count += 1
        return done_count
