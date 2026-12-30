from collections import defaultdict
from odoo import api, fields, models
from odoo.tools.safe_eval import safe_eval


class WorkspaceRuleMatch(models.Model):
    _name = "workspace.rule.match"
    _description = "Workspace Dynamic Rule Pending Match"
    _order = "due_milestone desc, id desc"

    tile_id = fields.Many2one("workspace.tile", required=True, ondelete="cascade", index=True)
    res_model = fields.Char(required=True, index=True)
    res_id = fields.Integer(required=True, index=True)
    patient_id = fields.Many2one("clinic.patient", ondelete="cascade", index=True)
    clinic_id = fields.Many2one("clinic.clinic", ondelete="set null", index=True)
    due_milestone = fields.Integer(default=0, index=True)
    uploaded_count = fields.Integer(default=0)
    reached_count = fields.Integer(default=0)
    last_synced = fields.Datetime(default=fields.Datetime.now)
    name = fields.Char(string="Summary")
    active = fields.Boolean(default=True, index=True)

    _sql_constraints = [
        ("uniq_tile_record", "unique(tile_id, res_model, res_id)", "One match per tile and source record."),
    ]

    @api.model
    def _refresh_for_patients(self, patient_ids=None, evidence_model=None, source_model=None, tile_ids=None):
        """Batched, zero-N+1 evaluator for all active dynamic milestone rules."""
        Tile = self.env["workspace.tile"].sudo()
        dom = [("active", "=", True), ("is_milestone_rule", "=", True)]
        if tile_ids:
            dom.append(("id", "in", list(tile_ids)))
        elif evidence_model and source_model:
            dom += ["|", ("rule_evidence_model", "=", evidence_model), ("rule_source_model", "=", source_model)]
        elif evidence_model:
            dom.append(("rule_evidence_model", "=", evidence_model))
        elif source_model:
            dom.append(("rule_source_model", "=", source_model))

        rules = Tile.search(dom)
        if not rules:
            return

        pid_list = list({int(p) for p in patient_ids if p}) if patient_ids is not None else None
        if pid_list is not None and not pid_list:
            return

        for tile in rules:
            self._sync_single_rule(tile, patient_ids=pid_list)

    @api.model
    def _sync_single_rule(self, tile, patient_ids=None):
        src_name = (tile.rule_source_model or "").strip()
        ev_name = (tile.rule_evidence_model or "").strip()
        if not src_name or not ev_name or src_name not in self.env or ev_name not in self.env:
            return

        milestones = sorted({int(x.strip()) for x in (tile.rule_milestones or "").split(",") if x.strip().isdigit()})
        if not milestones:
            return

        prog_f = (tile.rule_progress_field or "").strip()
        start_f = (tile.rule_start_date_field or "").strip()
        pat_f = (tile.rule_patient_field or "patient_id").strip()
        cl_f = (tile.rule_clinic_field or "clinic_id").strip()
        ev_link_f = (tile.rule_evidence_link_field or "patient_id").strip()
        ev_date_fields = [x.strip() for x in (tile.rule_evidence_date_fields or "create_date").split(",") if x.strip()]

        Src = self.env[src_name].sudo()
        Ev = self.env[ev_name].sudo()
        if prog_f not in Src._fields or pat_f not in Src._fields:
            return

        # 1. Single batched fetch of candidate source records
        try:
            base_dom = safe_eval(tile.rule_source_domain or "[]") if tile.rule_source_domain else []
        except Exception:
            base_dom = []
        src_dom = list(base_dom) + [(prog_f, ">=", milestones[0]), (pat_f, "!=", False)]
        if start_f and start_f in Src._fields:
            src_dom.append((start_f, "!=", False))
        if patient_ids is not None:
            src_dom.append((pat_f, "in", patient_ids))

        read_fields = list({f for f in ("id", prog_f, pat_f, start_f, cl_f) if f and f in Src._fields})
        rows = Src.search_read(src_dom, read_fields)

        # 2. Single batched fetch of evidence dates for those patients
        found_pids = list({r[pat_f][0] for r in rows if r.get(pat_f)})
        ev_dates_by_pid = defaultdict(list)
        if found_pids and ev_link_f in Ev._fields:
            ev_read_fields = [ev_link_f] + [f for f in ev_date_fields if f in Ev._fields]
            for er in Ev.search_read([(ev_link_f, "in", found_pids)], ev_read_fields):
                if not er.get(ev_link_f):
                    continue
                d = False
                for df in ev_date_fields:
                    val = er.get(df)
                    if val:
                        d = val.date() if hasattr(val, "date") else val
                        break
                if d:
                    ev_dates_by_pid[er[ev_link_f][0]].append(d)

        # 3. Compute desired pending rows in memory
        desired = {}
        for r in rows:
            pid = r[pat_f][0]
            p_name = r[pat_f][1]
            cid = r[cl_f][0] if (cl_f in r and r.get(cl_f)) else False
            prog_val = r.get(prog_f) or 0
            s_date = r.get(start_f) if start_f else False
            if s_date and hasattr(s_date, "date"):
                s_date = s_date.date()

            reached = [m for m in milestones if prog_val >= m]
            if not reached:
                continue
            ev_dates = ev_dates_by_pid.get(pid, ())
            uploaded = sum(1 for d in ev_dates if (not s_date or d >= s_date))
            if uploaded < len(reached):
                ms = reached[-1]
                desired[r["id"]] = {
                    "tile_id": tile.id,
                    "res_model": src_name,
                    "res_id": r["id"],
                    "patient_id": pid,
                    "clinic_id": cid,
                    "due_milestone": ms,
                    "uploaded_count": uploaded,
                    "reached_count": len(reached),
                    "name": f"{p_name} (Milestone {ms}: {uploaded}/{len(reached)})",
                    "last_synced": fields.Datetime.now(),
                    "active": True,
                }

        # 4. Diff against existing rows (write only changes, unlink resolved)
        ex_dom = [("tile_id", "=", tile.id), ("res_model", "=", src_name)]
        if patient_ids is not None:
            ex_dom.append(("patient_id", "in", patient_ids))
        existing_recs = self.sudo().with_context(active_test=False).search(ex_dom)
        existing_map = {rec.res_id: rec for rec in existing_recs}

        to_unlink = existing_recs.browse()
        for rid, rec in existing_map.items():
            target = desired.pop(rid, None)
            if target is None:
                to_unlink |= rec
            elif (
                rec.due_milestone != target["due_milestone"]
                or rec.uploaded_count != target["uploaded_count"]
                or rec.clinic_id.id != target["clinic_id"]
                or not rec.active
            ):
                rec.write(target)

        if to_unlink:
            to_unlink.write({"active": False, "due_milestone": 0, "last_synced": fields.Datetime.now()})
        if desired:
            self.sudo().create(list(desired.values()))

    @api.model
    def _cron_refresh_all_rules(self):
        self._refresh_for_patients()


class WorkspaceTileRuleExt(models.Model):
    _inherit = "workspace.tile"

    is_milestone_rule = fields.Boolean(string="Dynamic Milestone Rule", default=False)
    rule_source_model = fields.Char(string="Source Model", default="patient.enrollment")
    rule_source_domain = fields.Char(string="Source Base Domain", default="[('active', '=', True)]")
    rule_patient_field = fields.Char(string="Source Patient Field", default="patient_id")
    rule_clinic_field = fields.Char(string="Source Clinic Field", default="clinic_id")
    rule_progress_field = fields.Char(string="Progress Field", default="used_sessions")
    rule_start_date_field = fields.Char(string="Start Date Field", default="enrollment_date")
    rule_milestones = fields.Char(string="Milestones (comma-separated)", help="Example: 20,40,60,80")
    rule_evidence_model = fields.Char(string="Evidence Model", help="Example: patient.xray")
    rule_evidence_link_field = fields.Char(string="Evidence Patient Field", default="patient_id")
    rule_evidence_date_fields = fields.Char(
        string="Evidence Date Fields (priority order)",
        default="create_date",
        help="Comma-separated field names checked in order.",
    )

    def action_refresh_rule_matches(self):
        for tile in self.filtered("is_milestone_rule"):
            self.env["workspace.rule.match"].sudo()._sync_single_rule(tile)
        return True


# --- Ultra-lightweight instant hooks (early-return when unrelated fields change) ---

class PatientEnrollmentRuleHook(models.Model):
    _inherit = "patient.enrollment"
    _RULE_WATCH = {"used_sessions", "enrollment_date", "active", "clinic_id", "patient_id", "state"}

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        pids = recs.mapped("patient_id").ids
        if pids:
            self.env["workspace.rule.match"].sudo()._refresh_for_patients(pids, source_model="patient.enrollment")
        return recs

    def write(self, vals):
        res = super().write(vals)
        if self._RULE_WATCH.intersection(vals.keys()):
            pids = self.mapped("patient_id").ids
            if pids:
                self.env["workspace.rule.match"].sudo()._refresh_for_patients(pids, source_model="patient.enrollment")
        return res

    def unlink(self):
        pids = self.mapped("patient_id").ids
        res = super().unlink()
        if pids:
            self.env["workspace.rule.match"].sudo()._refresh_for_patients(pids, source_model="patient.enrollment")
        return res


class PatientXrayRuleHook(models.Model):
    _inherit = "patient.xray"

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        pids = recs.mapped("patient_id").ids
        if pids:
            self.env["workspace.rule.match"].sudo()._refresh_for_patients(pids, evidence_model="patient.xray")
        return recs

    def write(self, vals):
        pids_before = set(self.mapped("patient_id").ids)
        res = super().write(vals)
        if {"patient_id", "x_ray_actual_date", "date_taken"}.intersection(vals.keys()):
            pids = list(pids_before | set(self.mapped("patient_id").ids))
            if pids:
                self.env["workspace.rule.match"].sudo()._refresh_for_patients(pids, evidence_model="patient.xray")
        return res

    def unlink(self):
        pids = self.mapped("patient_id").ids
        res = super().unlink()
        if pids:
            self.env["workspace.rule.match"].sudo()._refresh_for_patients(pids, evidence_model="patient.xray")
        return res


class PatientBloodReportRuleHook(models.Model):
    _inherit = "patient.blood_report"

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        pids = recs.mapped("patient_id").ids
        if pids:
            self.env["workspace.rule.match"].sudo()._refresh_for_patients(pids, evidence_model="patient.blood_report")
        return recs

    def write(self, vals):
        pids_before = set(self.mapped("patient_id").ids)
        res = super().write(vals)
        if {"patient_id", "blood_report_actual_date", "blood_report_date"}.intersection(vals.keys()):
            pids = list(pids_before | set(self.mapped("patient_id").ids))
            if pids:
                self.env["workspace.rule.match"].sudo()._refresh_for_patients(pids, evidence_model="patient.blood_report")
        return res

    def unlink(self):
        pids = self.mapped("patient_id").ids
        res = super().unlink()
        if pids:
            self.env["workspace.rule.match"].sudo()._refresh_for_patients(pids, evidence_model="patient.blood_report")
        return res
