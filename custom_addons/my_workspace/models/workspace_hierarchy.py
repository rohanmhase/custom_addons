from odoo import api, fields, models
from odoo.exceptions import UserError


class WorkspaceDepartment(models.Model):
    _name = "workspace.department"
    _description = "Workspace Department"
    _order = "sequence, id"

    name = fields.Char(required=True)
    code = fields.Char(required=True, index=True)
    sequence = fields.Integer(default=10)
    tracking_mode = fields.Selection(
        [
            ("metabase", "Metabase Dynamic KPIs"),
            ("manual", "Self-Serve Manual KPIs / Tasks"),
        ],
        default="metabase",
        required=True,
    )
    active = fields.Boolean(default=True)
    hr_department_id = fields.Many2one(
        "hr.department",
        string="HR Department",
        help="Default hub hr.department used to pull employees into this workspace department.",
    )
    todo_models = fields.Char(
        string="My To-Do Models",
        help="Comma-separated res_model names shown in this department's My To-Do tab (blank = all).",
    )
    tab_ids = fields.One2many("workspace.tab", "department_id", string="Top Navigation Tabs")


class WorkspaceOrgNode(models.Model):
    _name = "workspace.org.node"
    _description = "Workspace Hierarchy Node (Isolated)"
    _parent_name = "parent_id"
    _parent_store = True
    _order = "role_rank, name"

    name = fields.Char(string="Role / Clinic Title", required=True)
    user_id = fields.Many2one("res.users", string="Assigned User", required=True, index=True)
    department_id = fields.Many2one("workspace.department", string="Primary Department", required=True, index=True)
    department_ids = fields.Many2many(
        "workspace.department",
        "workspace_org_node_department_rel",
        "node_id",
        "department_id",
        string="All Assigned Departments",
        help="Assign multiple departments (e.g. for Program Managers) so they can switch between them.",
    )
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
        default="bm",
    )
    role_rank = fields.Integer(compute="_compute_role_rank", store=True)
    parent_id = fields.Many2one("workspace.org.node", string="Reports To", ondelete="restrict", index=True)
    parent_path = fields.Char(index=True, unaccent=False)
    child_ids = fields.One2many("workspace.org.node", "parent_id", string="Direct Reports")
    clinic_code = fields.Char(string="Clinic / Location Code", help="Join key for clinic-scoped SQL/Metabase queries")
    external_hr_id = fields.Integer(string="Source HR Employee ID (Read-Only Ref)", index=True)
    active = fields.Boolean(default=True)

    @api.depends("role_level")
    def _compute_role_rank(self):
        ranks = {
            "head": 1,
            "dh": 2,
            "rm": 3,
            "cm": 4,
            "gm": 5,
            "bm": 6,
            "cs": 6,
            "rs": 6,
            "admin": 7,
            "dept_lead": 8,
        }
        for rec in self:
            rec.role_rank = ranks.get(rec.role_level, 99)

    @api.constrains("parent_id")
    def _check_parent_cycle(self):
        if not self._check_recursion():
            raise UserError("Circular reporting hierarchy is not allowed.")

    @api.model
    def _infer_role_and_dept(self, job_title, dept_name, default_dept):
        title = (job_title or "").lower()
        dname = (dept_name or "").lower()
        Dept = self.env["workspace.department"]

        role = "dept_lead"
        if any(k in title for k in ("head", "founder", "ceo", "director")):
            role = "head"
        elif "divisional" in title or title.startswith("dh") or " dh" in title:
            role = "dh"
        elif "regional manager" in title or title.startswith("rm") or " rm" in title:
            role = "rm"
        elif "cluster manager" in title or title.startswith("cm") or " cm" in title:
            role = "cm"
        elif "group manager" in title or title.startswith("gm") or " gm" in title:
            role = "gm"
        elif any(k in title for k in ("clinic manager", "branch manager")) or title.startswith("bm") or " bm" in title:
            role = "bm"
        elif "consulting" in title or title.startswith("cs") or " cs" in title:
            role = "cs"
        elif "regeneration" in title or title.startswith("rs") or " rs" in title:
            role = "rs"
        elif any(k in title for k in ("reception", "admin", "front desk")):
            role = "admin"

        dept = default_dept
        if role == "rs" or "rs" in dname or "regeneration" in title:
            dept = Dept.search([("code", "=", "RS")], limit=1) or dept
        elif role == "cs" or "cs" in dname or "consulting" in title:
            dept = Dept.search([("code", "=", "CS")], limit=1) or dept
        elif role in ("head", "dh", "rm", "cm", "gm", "bm") or "bm" in dname:
            dept = Dept.search([("code", "=", "BM")], limit=1) or dept
        elif role == "admin" or "adm" in dname:
            dept = Dept.search([("code", "=", "ADM")], limit=1) or dept
        elif "market" in dname or "growth" in title:
            dept = Dept.search([("code", "=", "MKT")], limit=1) or dept

        return role, dept

    @api.model
    def action_sync_from_hr_readonly(self):
        """Strictly READ-ONLY pull from hr.employee into workspace.org.node."""
        HrEmployee = self.env.get("hr.employee")
        if HrEmployee is None:
            raise UserError("HR module (hr.employee) is not installed in this database.")

        default_dept = self.env["workspace.department"].search([], limit=1)
        if not default_dept:
            raise UserError("Create at least one Workspace Department first.")

        employees = HrEmployee.sudo().search_read(
            [("active", "=", True), ("user_id", "!=", False)],
            ["id", "name", "user_id", "parent_id", "department_id", "job_title", "work_email"],
        )
        if not employees:
            return {"imported": 0, "updated": 0}

        emp_to_node = {}
        imported = 0
        updated = 0

        for emp in employees:
            user_id = emp["user_id"][0]
            dept_label = emp["department_id"][1] if emp.get("department_id") else ""
            role, dept = self._infer_role_and_dept(emp.get("job_title"), dept_label, default_dept)
            title = emp.get("job_title") or emp["name"]

            node = self.search([("external_hr_id", "=", emp["id"])], limit=1) or self.search(
                [("user_id", "=", user_id)], limit=1
            )
            vals = {
                "name": title,
                "user_id": user_id,
                "department_id": dept.id,
                "role_level": role,
                "external_hr_id": emp["id"],
            }
            if node:
                node.write(vals)
                updated += 1
            else:
                node = self.create(vals)
                imported += 1
            emp_to_node[emp["id"]] = node

        for emp in employees:
            parent_ref = emp.get("parent_id")
            if parent_ref and parent_ref[0] in emp_to_node:
                child_node = emp_to_node[emp["id"]]
                parent_node = emp_to_node[parent_ref[0]]
                if child_node.id != parent_node.id and child_node.parent_id.id != parent_node.id:
                    child_node.write({"parent_id": parent_node.id})

        self.env["workspace.access.rule"].apply_rules_for_nodes(self.browse([n.id for n in emp_to_node.values()]))
        return {"imported": imported, "updated": updated}

    @api.model
    def get_visible_subtree_ids(self, root_node_id=False):
        if root_node_id:
            return self.search([("id", "child_of", root_node_id)]).ids
        user_nodes = self.search([("user_id", "=", self.env.uid)])
        if not user_nodes:
            return self.search([]).ids if self.env.is_admin() else []
        return self.search([("id", "child_of", user_nodes.ids)]).ids

    @api.model
    def _get_auto_user_hr_vals(self, user):
        """Fetch job title, workspace department, and clinics from HR + res.users.
        Never touches parent_id ('Reports To') so reporting lines stay manual.
        """
        vals = {}
        if not user:
            return vals
        Emp = self.env["hr.employee"].sudo()
        Dept = self.env["workspace.department"].sudo()
        emp = Emp.search([("user_id", "=", user.id), ("active", "=", True)], limit=1)
        if emp:
            # Department from hr.employee
            if emp.department_id and "department_id" in self._fields:
                wdept = Dept.search([
                    ("hr_department_id", "=", emp.department_id.id),
                    ("active", "=", True),
                ], limit=1) or Dept.search([
                    ("code", "=ilike", (emp.department_id.name or "").strip()),
                    ("active", "=", True),
                ], limit=1)
                if wdept:
                    vals["department_id"] = wdept.id
            # Job title / name from hr.employee
            job_str = (
                getattr(emp, "job_title", False)
                or (emp.job_id.name if getattr(emp, "job_id", False) else False)
                or (emp.department_id.name if emp.department_id else False)
            )
            if job_str:
                if "job_title" in self._fields:
                    vals["job_title"] = job_str
                if "name" in self._fields and not self.name:
                    vals["name"] = job_str

        # Clinics from res.users.clinic_ids (auto-matched to whichever clinic field exists)
        if "clinic_ids" in user._fields and user.clinic_ids:
            clinics = user.clinic_ids.sudo()
            if "clinic_ids" in self._fields:
                vals["clinic_ids"] = [(6, 0, clinics.ids)]
            elif "clinic_id" in self._fields:
                vals["clinic_id"] = clinics[0].id
            elif "clinic_codes" in self._fields:
                vals["clinic_codes"] = ", ".join(clinics.mapped("display_name"))
        return vals

    def _apply_auto_user_hr_fields(self):
        for rec in self:
            if rec.user_id:
                vals = rec._get_auto_user_hr_vals(rec.user_id)
                if vals:
                    rec.with_context(skip_auto_hr_sync=True).write(vals)

    @api.onchange("user_id")
    def _onchange_user_id_autofill(self):
        if self.user_id:
            vals = self._get_auto_user_hr_vals(self.user_id)
            for k, v in vals.items():
                setattr(self, k, v)

    def action_sync_from_hr(self):
        """Create/link workspace.org.node records from hr.employee.department_id.
        Leaves manually configured role_level designations untouched.
        """
        Dept = self.env["workspace.department"].sudo()
        Emp = self.env["hr.employee"].sudo()
        Node = self.sudo()

        role_field = self._fields["role_level"]
        role_opts = role_field.selection(self) if callable(role_field.selection) else role_field.selection
        default_role = role_opts[-1][0] if role_opts else False

        created = 0
        existing_preserved = 0

        for wdept in Dept.search([("active", "=", True), ("hr_department_id", "!=", False)]):
            emps = Emp.search([
                ("department_id", "=", wdept.hr_department_id.id),
                ("user_id", "!=", False),
                ("active", "=", True),
            ])
            for emp in emps:
                node = Node.search([
                    ("user_id", "=", emp.user_id.id),
                    ("department_id", "=", wdept.id),
                ], limit=1)
                if node:
                    # Preserve manually assigned designation (role_level)
                    existing_preserved += 1
                    continue
                vals = {
                    "name": f"{wdept.code} - {emp.user_id.name}",
                    "department_id": wdept.id,
                    "user_id": emp.user_id.id,
                    "active": True,
                }
                if default_role:
                    vals["role_level"] = default_role
                Node.create(vals)
                created += 1

        return {"created": created, "existing_preserved": existing_preserved, "default_role": default_role}

# === PHASE 25: LIVE HR/USER SYNC ===
_STAFF_ROLE_BY_DEPT = {"BM": "bm", "RS": "rs", "CS": "cs", "ADM": "admin", "MKT": "dept_lead"}
_MANUAL_LEAD_ROLES = {"head", "dh", "rm", "cm", "gm"}


def _sync_org_nodes_for_users(env, users):
    if not users:
        return
    Node = env["workspace.org.node"].sudo()
    Emp = env["hr.employee"].sudo()
    Dept = env["workspace.department"].sudo()

    for user in users:
        nodes = Node.search([("user_id", "=", user.id)])
        if not nodes:
            continue
        emp = Emp.search([("user_id", "=", user.id), ("active", "=", True)], limit=1)
        vals = {}
        dept_code = ""
        if emp and emp.department_id:
            dept_code = (emp.department_id.name or "").strip().upper()
            wdept = Dept.search([("hr_department_id", "=", emp.department_id.id), ("active", "=", True)], limit=1)                 or Dept.search([("code", "=ilike", dept_code), ("active", "=", True)], limit=1)
            if wdept:
                vals["department_id"] = wdept.id
                dept_code = (wdept.code or dept_code).upper()
            job_str = getattr(emp, "job_title", False) or (emp.job_id.name if getattr(emp, "job_id", False) else False) or emp.department_id.name
            if job_str:
                if "job_title" in Node._fields:
                    vals["job_title"] = job_str
                if "name" in Node._fields:
                    vals["name"] = job_str

        if "clinic_ids" in user._fields:
            clinics = user.clinic_ids.sudo()
            if "clinic_ids" in Node._fields:
                vals["clinic_ids"] = [(6, 0, clinics.ids)]
            elif "clinic_id" in Node._fields:
                vals["clinic_id"] = clinics[0].id if clinics else False
            elif "clinic_codes" in Node._fields:
                vals["clinic_codes"] = ", ".join(clinics.mapped("display_name"))

        for node in nodes:
            node_vals = dict(vals)
            # Only update role_level for standard dept staff; never overwrite RM/CM/GM/DH/HEAD
            if "role_level" in Node._fields and dept_code in _STAFF_ROLE_BY_DEPT and node.role_level not in _MANUAL_LEAD_ROLES:
                node_vals["role_level"] = _STAFF_ROLE_BY_DEPT[dept_code]
            if node_vals:
                node.with_context(skip_org_autosync=True).write(node_vals)


class HrEmployeeWorkspaceSync(models.Model):
    _inherit = "hr.employee"

    def write(self, vals):
        res = super().write(vals)
        if not self.env.context.get("skip_org_autosync") and ({"department_id", "job_title", "job_id", "user_id"} & set(vals)):
            _sync_org_nodes_for_users(self.env, self.mapped("user_id"))
        return res


class ResUsersWorkspaceSync(models.Model):
    _inherit = "res.users"

    def write(self, vals):
        res = super().write(vals)
        if not self.env.context.get("skip_org_autosync") and "clinic_ids" in vals:
            _sync_org_nodes_for_users(self.env, self)
        return res
