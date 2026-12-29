# -*- coding: utf-8 -*-
import json
import logging

from markupsafe import Markup

from odoo import api, fields, models, _
from odoo.exceptions import AccessError

# ---- approval configuration ---------------------------------------------
# (*) = "protected": a change to any of these fields on an already-approved
# record is STAGED, not applied, until the record is approved again.
APPROVAL_SAFE_FIELDS = {
    "reminded_thresholds",
    "last_reminder_at",
    "approval_state",
    "approved_by",
    "approved_at",
    "pending_changes",
    "message_follower_ids",
    "message_ids",
    "activity_ids",
    # Payments-tab UI state — applies instantly, never staged
    "sheet_month",
    "sheet_year",
    "sheet_note",
}
APPROVAL_PROTECTED_FIELDS = None  # None = everything not listed above

# Never snapshot: technical / bookkeeping / derived fields. They only dump
# JSON walls into the log and are useless as staging baselines.
APPROVAL_NOISE_FIELDS = {
    "approval_fields_snapshot", "pending_changes", "pending_changes_summary",
    "display_name", "id", "create_uid", "create_date", "write_uid", "write_date",
    "__last_update",
}
APPROVAL_NOISE_PREFIXES = ("message_", "activity_", "website_message_")


class RentApprovalMixin(models.AbstractModel):
    """Staged-approval business logic shared by rent.owner and rent.agreement.

    Draft records are freely editable. Editing an APPROVED record does not
    change anything in use: the new values are STAGED (stored as JSON
    operations) and the record goes back to 'To Approve'. Old details stay
    live everywhere (views, sheets, exports) until an Approve action applies
    the staged values; Reject discards them and restores the old view.
    Approval stamps approver + timestamp and logs both versions in chatter.
    """

    _name = "rent.approval.mixin"
    _description = "Staged Approval Mixin"

    approval_state = fields.Selection(
        selection=[
            ("draft", "To Approve"),
            ("approved", "Approved"),
            ("rejected", "Rejected"),
        ],
        string="Approval Status",
        default="draft",
        required=True,
        copy=False,
        index=True,
    )
    approved_by = fields.Many2one(
        "res.users", string="Approved By", readonly=True, copy=False
    )
    approved_at = fields.Datetime(
        string="Approved On", readonly=True, copy=False
    )
    approval_fields_snapshot = fields.Text(
        string="Approved Values Snapshot",
        copy=False,
        help="Technical. Field values as of the last approval, used as the "
             "'old' baseline for staged changes.",
    )
    pending_changes = fields.Text(
        string="Pending Approval Changes",
        copy=False,
        help="Technical. Staged (not yet applied) field operations in JSON.",
    )
    pending_changes_summary = fields.Text(
        string="Pending Changes Summary",
        compute="_compute_pending_changes_summary",
    )

    # ---- field classification ---------------------------------------
    @api.model
    def _approval_is_protected(self, field_name):
        if field_name in APPROVAL_SAFE_FIELDS:
            return False
            if APPROVAL_PROTECTED_FIELDS is None:
                return True
            return field_name in APPROVAL_PROTECTED_FIELDS

        @api.model
        def _approval_is_stageable(self, field_name):
            """Only real stored business data is held back. Payments-tab UI
            fields and computed helpers always apply instantly."""
            field = self._fields.get(field_name)
            if field is None or not field.store:
                return False
            if field.type == "binary":
                return False
            return self._approval_is_protected(field_name)

        @api.model
        def _approval_is_stageable(self, field_name):
            """Only real stored business data is held back. Payments-tab UI
            fields and computed helpers always apply instantly."""
            field = self._fields.get(field_name)
            if field is None or not field.store:
                return False
            if field.type == "binary":
                return False
            return self._approval_is_protected(field_name)

    # ---- change detection helpers -----------------------------------
    def _approval_field_changed(self, field_name, old, new):
        field = self._fields.get(field_name)
        if field is not None and field.type in ("many2one",):
            old_id = old.id if hasattr(old, "id") else (old or False)
            new_id = new.id if hasattr(new, "id") else (new or False)
            return old_id != new_id
        if field is not None and field.type in ("one2many", "many2many"):
            # x2many writes are passed as command lists; compare command tuples
            return list(old or []) != list(new or [])
        return (old or False) != (new or False)

    def _approval_snapshot(self):
        self.ensure_one()
        snap = {}
        for fname in self._fields:
            if not self._fields[fname].store or fname in APPROVAL_SAFE_FIELDS:
                continue
            field = self._fields[fname]
            if field.type in ("one2many", "many2many", "binary", "many2one_reference"):
                continue
            if fname in APPROVAL_NOISE_FIELDS or fname.startswith(APPROVAL_NOISE_PREFIXES):
                continue
            if field.compute and not field.store:
                continue  # derived values drift on their own — not user edits
            try:
                value = self[fname]
            except Exception:
                continue
            if field.type == "many2one":
                snap[fname] = value.id if value else False
            elif field.type in ("date", "datetime"):
                snap[fname] = fields.Date.to_string(value) if value else False
            elif field.type in ("selection", "char", "text", "html"):
                snap[fname] = value or False
            elif field.type in ("integer", "float", "monetary"):
                snap[fname] = value or 0
            elif field.type == "boolean":
                snap[fname] = bool(value)
            else:
                snap[fname] = value or False
        return snap

    def _approval_request(self, extra_note=""):
        """Put the record back into the approval queue and log the request."""
        for rec in self:
            super(RentApprovalMixin, rec).write({"approval_state": "draft"})
            rec.message_post(
                body="Approval requested. The old details stay in use until "
                "an administrator approves." + (" %s" % extra_note if extra_note else ""),
                subtype_xmlid="mail.mt_note",
            )

    # ---- staging helpers ---------------------------------------------
    @api.model
    def _approval_json_value(self, field, value):
        """A value that survives the trip through JSON and back."""
        if field.type == "many2one":
            return value.id if hasattr(value, "id") else (value or False)
        if field.type == "date":
            return fields.Date.to_string(fields.Date.to_date(value)) if value else False
        if field.type == "datetime":
            return fields.Datetime.to_string(fields.Datetime.to_datetime(value)) if value else False
        if field.type in ("float", "monetary", "integer"):
            return value or 0
        if field.type == "boolean":
            return bool(value)
        return value or False

    @api.model
    def _approval_normalize_cmds(self, value):
        """x2many commands -> JSON-safe lists (dates become YYYY-MM-DD)."""
        out = []
        for cmd in value or []:
            if not isinstance(cmd, (list, tuple)) or not cmd:
                continue
            out.append(json.loads(json.dumps(list(cmd), default=str)))
        return out

    def _approval_cmd_label(self, field, cmd):
        """Readable one-liner for an x2many command (old -> new values)."""
        comodel = self.env[field.comodel_name]
        code = cmd[0]
        target = comodel.browse()
        if code in (1, 2, 3, 4) and len(cmd) > 1:
            target = comodel.browse(cmd[1]).exists()
        who = target.display_name if target else (comodel._description or "")
        if code == 0:
            names = ", ".join(
                comodel._fields[k].string or k
                for k in (cmd[2] or {}) if k in comodel._fields)
            return "New %s added (%s)" % (comodel._description, names or "details")
        if code == 1:
            parts = []
            for fname, new in (cmd[2] or {}).items():
                sub = comodel._fields.get(fname)
                if sub is None or sub.type in ("one2many", "many2many"):
                    continue
                parts.append("%s: %s → %s" % (
                    sub.string or fname,
                    self._approval_fmt(sub, target[fname] if target else False),
                    self._approval_fmt(sub, new),
                ))
            return "%s %s — %s" % (comodel._description, who,
                                   ", ".join(parts) or "changed")
        if code in (2, 3):
            return "%s %s removed" % (comodel._description, who)
        if code == 4:
            return "%s %s added" % (comodel._description, who)
        if code == 5:
            return "All %s removed" % (field.string or field.name)
        return "%s updated" % (field.string or field.name)

    def _approval_stage(self, vals):
        """Hold the change back: nothing is written, the change is queued."""
        self.ensure_one()
        ops = json.loads(self.pending_changes or "[]")
        labels = []
        for fname, value in vals.items():
            field = self._fields.get(fname)
            if field is None:
                continue
            if field.type in ("one2many", "many2many"):
                for cmd in self._approval_normalize_cmds(value):
                    if len(cmd) > 1 and cmd[0] in (1, 2, 3, 4):
                        # one pending change per child row: replace the old one
                        ops = [op for op in ops if not (
                                op.get("field") == fname and op.get("cmd")
                                and len(op["cmd"]) > 1 and op["cmd"][1] == cmd[1])]
                    label = self._approval_cmd_label(field, cmd)
                    ops.append({"field": fname, "cmd": cmd, "label": label})
                    labels.append(label)
                continue
            new_val = self._approval_json_value(field, value)
            old_val = self._approval_json_value(field, self[fname])
            ops = [op for op in ops if op.get("cmd") or op.get("field") != fname]
            if old_val == new_val:
                continue  # typed back the approved value -> nothing to approve
            ops.append({"field": fname, "value": new_val, "old": old_val})
            labels.append("%s: %s → %s" % (
                field.string or fname,
                self._approval_fmt(field, old_val),
                self._approval_fmt(field, new_val),
            ))
        self.with_context(rent_approval_skip=True).write(
            {"pending_changes": json.dumps(ops)})
        if not ops:
            return True
        self._approval_request(extra_note="Changed: %s" % (
                "; ".join(labels[:10]) or "pending changes updated"))
        return True

    # ---- staging write -----------------------------------------------
    APPROVAL_LOCKED_FIELDS = {"approval_state", "approved_by", "approved_at"}

    def write(self, vals):
        locked = set(vals) & self.APPROVAL_LOCKED_FIELDS
        if locked and not (self.env.su or self.env.user.has_group(
                "rent_agreements.group_rent_agreements_manager")):
            raise AccessError(_("Only an Administrator can change approval fields."))
        if self.env.context.get("rent_approval_skip") or self.env.context.get("ra_apply_direct"):
            return super(RentApprovalMixin, self.with_context(rent_approval_skip=True)).write(vals)

        stage_names = []
        for fname in vals:
            fld = self._fields.get(fname)
            if fld is None or not fld.store or fld.type == "binary":
                continue  # Payments-tab UI fields / computed helpers -> instant
            if fname in APPROVAL_SAFE_FIELDS:
                continue  # technical / Payments-tab UI fields -> instant
            stage_names.append(fname)
        if not stage_names:
            # Payments-tab UI fields only -> instant, never staged
            return super(RentApprovalMixin, self.with_context(rent_approval_skip=True)).write(vals)

        stage_vals = {k: vals[k] for k in stage_names}
        direct_vals = {k: v for k, v in vals.items() if k not in stage_vals}
        if direct_vals:
            super(RentApprovalMixin, self.with_context(rent_approval_skip=True)).write(direct_vals)

        # "has an approval history" = must be staged. A record that was never
        # approved is a draft and stays freely editable.
        approved_recs = self.filtered(
            lambda r: bool(r.approved_at) or bool(r.approval_fields_snapshot)
                      or r.approval_state in ("approved", "rejected")
                      or bool(r.pending_changes))
        fresh_recs = self - approved_recs
        if fresh_recs:
            # never approved -> ordinary draft editing
            super(RentApprovalMixin, fresh_recs.with_context(rent_approval_skip=True)).write(stage_vals)
            for rec in fresh_recs:
                rec._approval_request(
                    extra_note="Changed: %s" % ", ".join(sorted(stage_vals)))
        for rec in approved_recs:
            rec._approval_stage(stage_vals)
        return True

    # ---- staging create ----------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        if isinstance(vals_list, dict):
            vals_list = [vals_list]
        is_admin = self.env.su or self.env.user.has_group(
            "rent_agreements.group_rent_agreements_manager")
        for vals in vals_list:
            if not is_admin and vals.get("approval_state") == "draft":
                # the form always sends approval_state='draft' on a new record:
                # that is the default, not an approval change -> drop it
                vals.pop("approval_state")
            locked = set(vals or {}) & self.APPROVAL_LOCKED_FIELDS
            if locked and not is_admin:
                raise AccessError(_("Only an Administrator can change approval fields."))
        staged = {}
        for idx, vals in enumerate(vals_list):
            initial_state = vals.get("state", "draft")
            if initial_state != "draft":
                # Non-draft state on create is staged, not applied.
                staged[idx] = initial_state
                vals["state"] = "draft"
        records = super().create(vals_list)
        for idx, staged_state in staged.items():
            rec = records[idx]
            ops = json.loads(rec.pending_changes or "[]")
            ops.append({"field": "state", "value": staged_state, "old": "draft"})
            rec.pending_changes = json.dumps(ops)
            rec.message_post(
                body="Initial state '%s' is staged and will be applied after approval."
                     % staged_state,
                subtype_xmlid="mail.mt_note",
            )
            rec._approval_request(
                extra_note="The new record is waiting for approval; the staged "
                           "state is shown as 'Pending Changes'."
            )
        return records

    # ---- actions ------------------------------------------------------
    def action_approve(self):
        """Apply the staged changes and stamp the approval."""
        for rec in self:
            if not (self.env.su or self.env.user.has_group("rent_agreements.group_rent_agreements_manager")):
                raise AccessError(_("Only an Administrator can approve."))
            ops = json.loads(rec.pending_changes or "[]")
            apply_vals = {}
            for op in ops:
                if not isinstance(op, dict) or "field" not in op:
                    continue
                fname = op["field"]
                field = rec._fields.get(fname)
                if field is None:
                    continue
                if op.get("cmd"):
                    # owner line / rent period command, replayed on approve
                    apply_vals.setdefault(fname, []).append(tuple(op["cmd"]))
                    continue
                if field.type in ("one2many", "many2many"):
                    continue
                if field.type in ("many2one", "date", "datetime"):
                    apply_vals[fname] = op.get("value") or False
                else:
                    apply_vals[fname] = op.get("value")
            if apply_vals:
                rec.sudo().with_context(
                    rent_approval_skip=True, ra_apply_direct=True
                ).write(apply_vals)
            rec.with_context(rent_approval_skip=True).write({"pending_changes": False})
            rec.with_context(rent_approval_skip=True).write({
                "approval_fields_snapshot": json.dumps(rec._approval_snapshot()),
                "approved_by": self.env.uid,
                "approved_at": fields.Datetime.now(),
                "approval_state": "approved",
            })
            rec.message_post(
                body=rec._approval_log_html(ops),
                subtype_xmlid="mail.mt_note",
            )
            if "create_uid" in rec._fields and rec.create_uid:
                rec.message_notify(
                    partner_ids=rec.create_uid.partner_id.ids,
                    body="Your %s '%s' has been APPROVED by %s."
                         % (
                             rec._description.lower(),
                             rec.display_name,
                             self.env.user.display_name,
                         ),
                    subtype_xmlid="mail.mt_note",
                )
        return True

    def action_reject(self):
        """Discard staged changes and restore the approved details."""
        for rec in self:
            if not (self.env.su or self.env.user.has_group("rent_agreements.group_rent_agreements_manager")):
                raise AccessError(_("Only an Administrator can reject."))
            had_approval = bool(rec.approved_at)
            ops = json.loads(rec.pending_changes or "[]")
            rec.pending_changes = False
            if not had_approval:
                rec.sudo().unlink()
                continue
            rec.with_context(rent_approval_skip=True).write({"approval_state": "rejected"})
            rec.message_post(
                body=rec._approval_reject_html(ops),
                subtype_xmlid="mail.mt_note",
            )
            if "create_uid" in rec._fields and rec.create_uid:
                rec.message_notify(
                    partner_ids=rec.create_uid.partner_id.ids,
                    body="Your %s '%s' has been REJECTED by %s."
                    % (
                        rec._description.lower(),
                        rec.display_name,
                        self.env.user.display_name,
                    ),
                    subtype_xmlid="mail.mt_note",
                )
        return True

    # ---- display helpers ----------------------------------------------
    def _approval_op_items(self, ops):
        """[(label, old_text, new_text)] for chatter / pending banner."""
        self.ensure_one()
        items = []
        for op in ops or []:
            if not isinstance(op, dict):
                continue
            if op.get("cmd"):
                items.append((op.get("label") or "Line change", None, None))
                continue
            fname = op.get("field")
            field = self._fields.get(fname)
            if field is None:
                continue
            items.append((
                field.string or fname,
                self._approval_fmt(field, op.get("old")),
                self._approval_fmt(field, op.get("value")),
            ))
        return items

    @api.depends("pending_changes")
    def _compute_pending_changes_summary(self):
        for rec in self:
            lines = []
            for label, old, new in rec._approval_op_items(
                    json.loads(rec.pending_changes or "[]")):
                if old is None and new is None:
                    lines.append("• %s" % label)
                else:
                    lines.append("• %s: %s → %s" % (label, old, new))
            rec.pending_changes_summary = "\n".join(lines) or False

    def _approval_log_html(self, ops):
        """One clean chatter message: who approved, when, and exactly which
        staged changes were applied. Markup body -> HTML renders properly."""
        self.ensure_one()
        head = Markup("<p><b>Approved</b> by %s on %s</p>") % (
            self.env.user.display_name,
            fields.Datetime.to_string(fields.Datetime.now()),
        )
        items = []
        for label, old, new in self._approval_op_items(ops):
            if old is None and new is None:
                items.append(Markup("<li>%s</li>") % label)
            else:
                items.append(Markup("<li><b>%s</b>: %s → %s</li>") % (label, old, new))
        if not items:
            return head + Markup("<p>No pending changes.</p>")
        return head + Markup("<p>Applied changes:</p><ul>%s</ul>") % Markup("").join(items)

    def _approval_reject_html(self, ops):
        """Chatter message for a rejection: what was discarded, nothing else."""
        self.ensure_one()
        head = Markup("<p><b>Rejected</b> by %s on %s</p>") % (
            self.env.user.display_name,
            fields.Datetime.to_string(fields.Datetime.now()),
        )
        note = Markup(
            "<p>Nothing was changed in the working data — the approved details "
            "stay exactly as they were.</p>")
        items = []
        for label, old, new in self._approval_op_items(ops):
            if old is None and new is None:
                items.append(Markup("<li>%s</li>") % label)
            else:
                items.append(Markup("<li><b>%s</b>: %s → %s (discarded)</li>")
                             % (label, old, new))
        if not items:
            return head + note
        return head + note + Markup("<p>Discarded changes:</p><ul>%s</ul>") % Markup("").join(items)

    def _approval_fmt(self, field, value):
        """Readable values: names, labels, dates, numbers — never raw ids."""
        if field.type == "boolean":
            return "Yes" if value else "No"
        if field.type == "integer":
            return str(int(value or 0))
        if field.type in ("float", "monetary"):
            return "{:,.2f}".format(float(value or 0.0))
        if hasattr(value, "display_name"):
            return value.display_name or "–"
        if value in (False, None, ""):
            return "–"
        if field.type == "many2one" and isinstance(value, int):
            rec = self.env[field.comodel_name].browse(value).exists()
            return rec.display_name or "–"
        if field.type == "selection":
            return dict(field._description_selection(self.env)).get(value, str(value))
        if field.type == "date":
            d = fields.Date.to_date(value)
            return d.strftime("%m-%d-%Y") if d else "–"
        if field.type == "datetime":
            dt = fields.Datetime.to_datetime(value)
            return dt.strftime("%m-%d-%Y %H:%M") if dt else "–"
        return str(value)