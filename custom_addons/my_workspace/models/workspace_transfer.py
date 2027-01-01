from datetime import timedelta
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError


class WorkspaceTransferRequest(models.Model):
    _name = "workspace.transfer.request"
    _description = "Workspace To-Do Transfer Request"
    _order = "create_date desc, id desc"

    name = fields.Char(string="Reference", compute="_compute_name", store=True)
    assignment_id = fields.Many2one(
        "workspace.task.assignment",
        string="Task Assignment",
        required=True,
        ondelete="cascade",
        index=True,
    )
    department_id = fields.Many2one(
        "workspace.department",
        string="Department",
        required=True,
        index=True,
    )
    from_user_id = fields.Many2one(
        "res.users",
        string="From User",
        required=True,
        default=lambda self: self.env.user,
        index=True,
    )
    to_user_id = fields.Many2one(
        "res.users",
        string="Transfer To",
        required=True,
        index=True,
    )
    approver_id = fields.Many2one(
        "res.users",
        string="Approver",
        required=True,
        index=True,
    )
    reason = fields.Char(string="Reason")
    state = fields.Selection(
        [
            ("pending", "Pending Approval"),
            ("approved", "Approved"),
            ("rejected", "Rejected"),
            ("expired", "Expired (24h)"),
        ],
        string="Status",
        default="pending",
        required=True,
        index=True,
    )
    expires_at = fields.Datetime(
        string="Expires At",
        required=True,
        default=lambda self: fields.Datetime.now() + timedelta(hours=24),
        index=True,
    )
    decided_by = fields.Many2one("res.users", string="Decided By", readonly=True)
    decided_at = fields.Datetime(string="Decided At", readonly=True)

    @api.depends("from_user_id", "to_user_id", "assignment_id")
    def _compute_name(self):
        for rec in self:
            src = rec.from_user_id.name or "?"
            dst = rec.to_user_id.name or "?"
            rec.name = f"Transfer: {src} -> {dst}"

    @api.constrains("from_user_id", "to_user_id", "department_id")
    def _check_same_department(self):
        Node = self.env["workspace.org.node"].sudo()
        for rec in self:
            if rec.from_user_id == rec.to_user_id:
                raise ValidationError(_("You cannot transfer a To-Do to yourself."))
            if not rec.to_user_id.active:
                raise ValidationError(_("Target user must be active."))
            in_dept = Node.search_count([
                ("user_id", "=", rec.to_user_id.id),
                ("department_id", "=", rec.department_id.id),
                ("active", "=", True),
            ])
            if not in_dept:
                raise ValidationError(
                    _("Transfers are only allowed to active users in the same department (%s).")
                    % rec.department_id.name
                )

    @api.model
    def _resolve_superior_approver(self, user, department):
        """Walk up the org tree to find the first active superior.
        1) Follow parent_id chain on workspace.org.node if present.
        2) Otherwise step up role_level tiers inside the same department (then globally).
        3) Final fallback: an active System Admin so requests are never stuck.
        """
        Node = self.env["workspace.org.node"].sudo()
        req_node = Node.search([
            ("user_id", "=", user.id),
            ("department_id", "=", department.id),
            ("active", "=", True),
        ], limit=1) or Node.search([
            ("user_id", "=", user.id),
            ("active", "=", True),
        ], limit=1)

        # 1. Walk explicit parent_id chain upward
        if req_node and "parent_id" in Node._fields:
            seen = set()
            curr = req_node.parent_id
            while curr and curr.id not in seen:
                seen.add(curr.id)
                if curr.active and curr.user_id and curr.user_id.active and curr.user_id.id != user.id:
                    return curr.user_id
                curr = curr.parent_id

        # 2. Walk role_level hierarchy ladder upward
        role_field = Node._fields.get("role_level")
        if role_field:
            opts = role_field.selection(Node) if callable(role_field.selection) else role_field.selection
            # Expected top-down order (e.g. head, dh, gm, cm, rm, ...). Reverse to walk upward.
            keys = [k for k, _ in (opts or [])]
            if req_node and req_node.role_level in keys:
                idx = keys.index(req_node.role_level)
                higher_keys = list(reversed(keys[:idx]))
            else:
                higher_keys = list(reversed(keys))

            for rk in higher_keys:
                # Prefer same department first, then any department
                cand = Node.search([
                    ("role_level", "=", rk),
                    ("department_id", "=", department.id),
                    ("active", "=", True),
                    ("user_id", "!=", False),
                    ("user_id", "!=", user.id),
                ], limit=1) or Node.search([
                    ("role_level", "=", rk),
                    ("active", "=", True),
                    ("user_id", "!=", False),
                    ("user_id", "!=", user.id),
                ], limit=1)
                if cand and cand.user_id and cand.user_id.active:
                    return cand.user_id

        # 3. Final safety net: System Admin
        admin_group = self.env.ref("my_workspace.group_my_workspace_admin", raise_if_not_found=False)
        if admin_group:
            admin = admin_group.users.filtered(lambda u: u.active and u.id != user.id)[:1]
            if admin:
                return admin
            return admin_group.users.filtered("active")[:1]
        return self.env.user

    @api.model
    def request_transfer(self, assignment_id, to_user_id, reason=""):
        """Create a 24h transfer request routed to the first available superior."""
        self.cron_expire_pending_requests()
        assignment = self.env["workspace.task.assignment"].sudo().browse(int(assignment_id))
        if not assignment.exists():
            raise UserError(_("Task assignment not found."))

        user = self.env.user
        is_admin = user.has_group("my_workspace.group_my_workspace_admin")
        if not is_admin and assignment.owner_user_id != user:
            raise AccessError(_("You can only request transfer for your own To-Do."))

        # Prevent duplicate active requests for the same assignment
        existing = self.sudo().search([
            ("assignment_id", "=", assignment.id),
            ("state", "=", "pending"),
            ("expires_at", ">", fields.Datetime.now()),
        ], limit=1)
        if existing:
            raise UserError(_("A pending transfer request already exists for this task."))

        dept = assignment.department_id
        if not dept:
            raise UserError(_("This task has no department assigned."))

        approver = self._resolve_superior_approver(user, dept)
        req = self.sudo().create({
            "assignment_id": assignment.id,
            "department_id": dept.id,
            "from_user_id": assignment.owner_user_id.id or user.id,
            "to_user_id": int(to_user_id),
            "approver_id": approver.id,
            "reason": (reason or "").strip(),
            "state": "pending",
            "expires_at": fields.Datetime.now() + timedelta(hours=24),
        })
        return {
            "id": req.id,
            "approver": approver.name,
            "expires_at": fields.Datetime.to_string(req.expires_at),
        }

    def action_approve(self):
        self.ensure_one()
        self.cron_expire_pending_requests()
        if self.state != "pending":
            raise UserError(_("This transfer request is no longer pending (status: %s).") % self.state)
        if self.env.user != self.approver_id and not self.env.user.has_group("my_workspace.group_my_workspace_admin"):
            raise AccessError(_("Only the assigned approver (%s) can approve this request.") % self.approver_id.name)

        assignment = self.assignment_id.sudo()
        vals = {"owner_user_id": self.to_user_id.id}
        if "is_manual_transfer" in assignment._fields:
            vals["is_manual_transfer"] = True
        if "owner_source" in assignment._fields:
            vals["owner_source"] = "manual_transfer"
        assignment.write(vals)

        # Shift linked mail.activity if present
        if "activity_id" in assignment._fields and assignment.activity_id:
            assignment.activity_id.sudo().write({"user_id": self.to_user_id.id})

        self.write({
            "state": "approved",
            "decided_by": self.env.user.id,
            "decided_at": fields.Datetime.now(),
        })
        return True

    def action_reject(self):
        self.ensure_one()
        self.cron_expire_pending_requests()
        if self.state != "pending":
            raise UserError(_("This transfer request is no longer pending (status: %s).") % self.state)
        if self.env.user != self.approver_id and not self.env.user.has_group("my_workspace.group_my_workspace_admin"):
            raise AccessError(_("Only the assigned approver (%s) can reject this request.") % self.approver_id.name)

        self.write({
            "state": "rejected",
            "decided_by": self.env.user.id,
            "decided_at": fields.Datetime.now(),
        })
        return True

    @api.model
    def cron_expire_pending_requests(self):
        """Auto-expire pending transfer requests older than 24 hours."""
        now = fields.Datetime.now()
        stale = self.sudo().search([
            ("state", "=", "pending"),
            ("expires_at", "<=", now),
        ])
        if stale:
            stale.write({"state": "expired"})
        return len(stale)
