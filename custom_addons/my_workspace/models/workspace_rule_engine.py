import logging
from collections import defaultdict
from odoo import api, fields, models
from odoo.tools.safe_eval import safe_eval


_logger = logging.getLogger(__name__)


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
            try:
                with self.env.cr.savepoint():
                    self._sync_single_rule(tile, patient_ids=pid_list)
            except Exception:
                _logger.exception("my_workspace rule sync failed for tile=%s patients=%s", tile.id, pid_list)

    @api.model
    def _effective_cutoff_date(self, tile):
        """Return effective start date: max(rule_min_start_date, today_ist - rule_lookback_days)."""
        from datetime import timedelta
        ist_today = (fields.Datetime.now() + timedelta(hours=5, minutes=30)).date()
        min_date = tile.rule_min_start_date
        lookback = tile.rule_lookback_days or 0
        if lookback > 0:
            rolling = ist_today - timedelta(days=lookback)
            return max(min_date, rolling) if min_date else rolling
        return min_date or False

    @api.model
    def _sync_single_rule(self, tile, patient_ids=None):
        if getattr(tile, "rule_mode", "none") != "none":
            tile._sync_generic_rule(patient_ids=patient_ids)
            return
        src_name = (tile.rule_source_model or "").strip()
        ev_name = (tile.rule_evidence_model or "").strip()
        if not src_name or not ev_name or src_name not in self.env or ev_name not in self.env:
            return
        if src_name == "patient.session" and ev_name == "patient.assessment":
            self._sync_rs_followup_rule(tile, patient_ids=patient_ids)
            return
        if src_name == "patient.session" and ev_name == "patient.walking_test":
            self._sync_rs_walking_test_rule(tile, patient_ids=patient_ids)
            return
        if src_name == "clinic.patient" and ev_name == "patient.case_taking":
            self._sync_cs_case_taking_rule(tile, patient_ids=patient_ids)
            return
        if src_name == "patient.enrollment" and ev_name == "patient.daily_followup":
            self._sync_cs_followup_rule(tile, patient_ids=patient_ids)
            return
        if src_name == "patient.walking_test" and ev_name == "patient.daily_followup":
            self._sync_cs_walking_test_rule(tile, patient_ids=patient_ids)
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
        cutoff_date = self._effective_cutoff_date(tile)
        if start_f and start_f in Src._fields:
            src_dom.append((start_f, "!=", False))
            if cutoff_date:
                src_dom.append((start_f, ">=", cutoff_date))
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
    def _sync_rs_followup_rule(self, tile, patient_ids=None):
        """RS Due Follow-up evaluator matching Followup_RS.txt (1st: Day 5 / >=2 therapy days, next: +7d)."""
        params = []
        pat_filter = ""
        cutoff_sql = ""
        cutoff_date = self._effective_cutoff_date(tile)
        if cutoff_date:
            cutoff_sql = "AND cp.enroll_date >= %s"
            params.append(cutoff_date)
        if patient_ids is not None:
            pids = [int(i) for i in patient_ids if i]
            if not pids:
                return
            pat_filter = "AND cp.id = ANY(%s)"
            params.append(pids)

        sql = f"""
        WITH Params AS (
            SELECT (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Kolkata')::date AS report_date
        ),
        TherapyStats AS (
            SELECT ps.patient_id,
                   MIN(ps.session_date) AS first_therapy_date,
                   MAX(ps.session_date) AS last_therapy_date,
                   COUNT(DISTINCT ps.session_date) AS total_therapy_days
            FROM patient_session ps
            CROSS JOIN Params p
            WHERE ps.session_date <= p.report_date
            GROUP BY ps.patient_id
        ),
        FollowupStats AS (
            SELECT pa.patient_id,
                   MAX(pa.assessment_date) AS last_followup_date,
                   COUNT(DISTINCT pa.assessment_date) AS followup_count
            FROM patient_assessment pa
            CROSS JOIN Params p
            WHERE pa.assessment_date <= p.report_date
            GROUP BY pa.patient_id
        ),
        PatientSchedule AS (
            SELECT cp.id AS patient_id,
                   cp.name AS patient_name,
                   COALESCE(cp.base_clinic_id, cp.clinic_id) AS clinic_id,
                   ts.last_therapy_date,
                   COALESCE(fs.followup_count, 0) AS followup_count,
                   CASE
                       WHEN fs.last_followup_date IS NOT NULL
                           THEN (fs.last_followup_date + INTERVAL '7 days')::date
                       WHEN ts.total_therapy_days >= 2
                           THEN (ts.first_therapy_date + INTERVAL '4 days')::date
                       ELSE NULL
                   END AS upcoming_followup,
                   p.report_date
            FROM clinic_patient cp
            CROSS JOIN Params p
            LEFT JOIN TherapyStats ts ON ts.patient_id = cp.id
            LEFT JOIN FollowupStats fs ON fs.patient_id = cp.id
            WHERE cp.patient_status = 'active'
              {cutoff_sql}
              {pat_filter}
              AND (fs.last_followup_date IS NOT NULL OR ts.total_therapy_days >= 2)
        )
        SELECT patient_id, patient_name, clinic_id, followup_count,
               CASE WHEN upcoming_followup < report_date THEN (report_date - upcoming_followup) ELSE 0 END AS missed_days
        FROM PatientSchedule
        WHERE upcoming_followup <= report_date
          AND (
              upcoming_followup = report_date
              OR (upcoming_followup < report_date AND last_therapy_date IS NOT NULL AND (report_date - last_therapy_date) < 5)
          )
        """
        self.env.cr.execute(sql, params)
        rows = self.env.cr.fetchall()
        now_dt = fields.Datetime.now()
        desired = {}
        for pid, p_name, cid, f_cnt, missed_days in rows:
            status_lbl = f"Missed {missed_days}d" if missed_days > 0 else "Due Today"
            desired[pid] = {
                "tile_id": tile.id,
                "res_model": "clinic.patient",
                "res_id": pid,
                "patient_id": pid,
                "clinic_id": cid or False,
                "due_milestone": missed_days or 0,
                "uploaded_count": f_cnt or 0,
                "reached_count": (f_cnt or 0) + 1,
                "name": f"{p_name} ({status_lbl})",
                "last_synced": now_dt,
                "active": True,
            }

        ex_dom = [("tile_id", "=", tile.id), ("res_model", "=", "clinic.patient")]
        if patient_ids is not None:
            ex_dom.append(("patient_id", "in", [int(i) for i in patient_ids if i]))
        existing_recs = self.sudo().with_context(active_test=False).search(ex_dom)
        existing_map = {rec.res_id: rec for rec in existing_recs}

        to_archive = existing_recs.browse()
        for rid, rec in existing_map.items():
            target = desired.pop(rid, None)
            if target is None:
                to_archive |= rec
            elif (
                rec.due_milestone != target["due_milestone"]
                or rec.uploaded_count != target["uploaded_count"]
                or rec.clinic_id.id != target["clinic_id"]
                or not rec.active
            ):
                rec.write(target)

        if to_archive:
            to_archive.write({"active": False, "due_milestone": 0, "last_synced": now_dt})
        if desired:
            self.sudo().create(list(desired.values()))

    @api.model
    def _cron_refresh_all_rules(self):
        self._refresh_for_patients()


    @api.model
    def _sync_rs_walking_test_rule(self, tile, patient_ids=None):
        """RS Walking test follow-up: due within 2 days of first RS therapy or follow-up."""
        params = []
        pat_filter = ""
        wt_cutoff_sql = ""
        cutoff_date = self._effective_cutoff_date(tile)
        if cutoff_date:
            wt_cutoff_sql = "AND f.first_rs_date >= %s"
            params.append(cutoff_date)
        if patient_ids is not None:
            pids = [int(i) for i in patient_ids if i]
            if not pids:
                return
            pat_filter = "AND cp.id = ANY(%s)"
            params.append(pids)

        sql = f"""
        WITH Params AS (
            SELECT (CURRENT_TIMESTAMP AT TIME ZONE 'Asia/Kolkata')::date AS report_date
        ),
        first_rs AS (
            SELECT patient_id, MIN(dt) AS first_rs_date
            FROM (
                SELECT patient_id, session_date AS dt
                FROM patient_session
                WHERE active = TRUE AND session_date IS NOT NULL
                UNION ALL
                SELECT patient_id, assessment_date AS dt
                FROM patient_assessment
                WHERE assessment_date IS NOT NULL
            ) t
            GROUP BY patient_id
        ),
        wt AS (
            SELECT patient_id, MAX(walking_test_date) AS last_wt_date
            FROM patient_walking_test
            WHERE active = TRUE AND walking_test_date IS NOT NULL
            GROUP BY patient_id
        )
        SELECT cp.id AS patient_id,
               cp.name AS patient_name,
               COALESCE(cp.base_clinic_id, cp.clinic_id) AS clinic_id,
               GREATEST(0, (p.report_date - (f.first_rs_date + 2)))::int AS overdue_days
        FROM first_rs f
        CROSS JOIN Params p
        JOIN clinic_patient cp ON cp.id = f.patient_id AND cp.active = TRUE AND cp.patient_status = 'active'
        LEFT JOIN wt ON wt.patient_id = f.patient_id
        WHERE (wt.last_wt_date IS NULL OR wt.last_wt_date < f.first_rs_date)
          {wt_cutoff_sql}
          {pat_filter}
        """
        self.env.cr.execute(sql, params)
        rows = self.env.cr.fetchall()
        now_dt = fields.Datetime.now()
        desired = {}
        for pid, p_name, cid, overdue_days in rows:
            lbl = f"Overdue {overdue_days}d" if overdue_days > 0 else "Due (<=2d)"
            desired[pid] = {
                "tile_id": tile.id,
                "res_model": "clinic.patient",
                "res_id": pid,
                "patient_id": pid,
                "clinic_id": cid or False,
                "due_milestone": overdue_days or 0,
                "uploaded_count": 0,
                "reached_count": 1,
                "name": f"{p_name} ({lbl})",
                "last_synced": now_dt,
                "active": True,
            }

        ex_dom = [("tile_id", "=", tile.id), ("res_model", "=", "clinic.patient")]
        if patient_ids is not None:
            ex_dom.append(("patient_id", "in", [int(i) for i in patient_ids if i]))
        existing_recs = self.sudo().with_context(active_test=False).search(ex_dom)
        existing_map = {rec.res_id: rec for rec in existing_recs}

        to_archive = existing_recs.browse()
        for rid, rec in existing_map.items():
            target = desired.pop(rid, None)
            if target:
                rec.write(target)
            elif rec.active:
                to_archive |= rec

        if to_archive:
            to_archive.write({"active": False, "due_milestone": 0, "last_synced": now_dt})
        if desired:
            self.sudo().create(list(desired.values()))

    def _sync_cs_case_taking_rule(self, tile, patient_ids=None):
        """CS-only rule: today's IST registrations without active patient_case_taking.
        Excludes left_without_consultation; includes blank/null treatment_status.
        """
        from datetime import date, datetime
        import pytz

        today_ist = datetime.now(pytz.timezone("Asia/Kolkata")).date()
        cutoff_date = date(2026, 12, 1)
        now_dt = fields.Datetime.now()
        params = [cutoff_date, today_ist]
        pat_filter = ""
        if patient_ids:
            pids = [int(x) for x in patient_ids if x]
            if not pids:
                return
            pat_filter = "AND cp.id = ANY(%s)"
            params.append(pids)

        sql = f"""
            SELECT cp.id, cp.name, cp.base_clinic_id, cp.enroll_date
            FROM clinic_patient cp
            WHERE cp.active = TRUE
              AND cp.enroll_date >= %s
              AND cp.enroll_date <= %s
              AND COALESCE(cp.treatment_status, '') <> 'left_without_consultation'
              AND NOT EXISTS (
                  SELECT 1
                  FROM patient_case_taking pct
                  WHERE pct.patient_id = cp.id
                    AND pct.active = TRUE
              )
              {pat_filter}
        """
        self.env.cr.execute(sql, params)
        rows = self.env.cr.fetchall()

        desired = {}
        for pid, p_name, cid, enroll_date in rows:
            desired[pid] = {
                "tile_id": tile.id,
                "res_model": "clinic.patient",
                "res_id": pid,
                "patient_id": pid,
                "clinic_id": cid or False,
                "due_milestone": 0,
                "uploaded_count": 0,
                "reached_count": 1,
                "name": f"{p_name} (Case taking pending)",
                "last_synced": now_dt,
                "active": True,
            }

        ex_dom = [("tile_id", "=", tile.id), ("res_model", "=", "clinic.patient")]
        if patient_ids is not None:
            ex_dom.append(("patient_id", "in", [int(i) for i in patient_ids if i]))
        existing_recs = self.sudo().with_context(active_test=False).search(ex_dom)
        existing_map = {rec.res_id: rec for rec in existing_recs}

        to_archive = existing_recs.browse()
        for rid, rec in existing_map.items():
            target = desired.pop(rid, None)
            if target:
                rec.write(target)
            elif rec.active:
                to_archive |= rec

        if to_archive:
            to_archive.write({"active": False, "due_milestone": 0, "last_synced": now_dt})
        if desired:
            self.sudo().create(list(desired.values()))


    def _sync_cs_followup_rule(self, tile, patient_ids=None):
        """CS-only dynamic rule driven by ir.config_parameter:
        - my_workspace.cs_followup_interval_days (default: 3)
        - my_workspace.cs_followup_min_sessions (default: 5)
        - my_workspace.cs_followup_cutoff_date (default: 2026-12-01)
        - my_workspace.cs_followup_include_day1 (default: 1)
        Auto-clears when an active patient_daily_followup exists today by the latest
        active patient_case_taking doctor.
        """
        from datetime import date, datetime
        import pytz

        ICP = self.env["ir.config_parameter"].sudo()
        try:
            interval_days = max(1, int(ICP.get_param("my_workspace.cs_followup_interval_days", "3")))
        except (TypeError, ValueError):
            interval_days = 3
        try:
            min_sessions = max(1, int(ICP.get_param("my_workspace.cs_followup_min_sessions", "5")))
        except (TypeError, ValueError):
            min_sessions = 5
        cutoff_str = (ICP.get_param("my_workspace.cs_followup_cutoff_date", "2026-12-01") or "2026-12-01").strip()
        try:
            cutoff_date = date.fromisoformat(cutoff_str)
        except ValueError:
            cutoff_date = date(2026, 12, 1)
        include_day1 = str(ICP.get_param("my_workspace.cs_followup_include_day1", "1")).strip().lower() in ("1", "true", "yes")

        today_ist = datetime.now(pytz.timezone("Asia/Kolkata")).date()
        now_dt = fields.Datetime.now()

        params = [today_ist, cutoff_date, min_sessions, interval_days, include_day1]
        pat_filter = ""
        if patient_ids:
            pids = [int(x) for x in patient_ids if x]
            if not pids:
                return
            pat_filter = "AND cp.id = ANY(%s)"
            params.append(pids)

        sql = f"""
            WITH Params AS (
                SELECT
                    %s::DATE AS today_dt,
                    %s::DATE AS cutoff_dt,
                    %s::INTEGER AS min_sessions,
                    %s::INTEGER AS interval_days,
                    %s::BOOLEAN AS include_day1
            ),
            Patients AS (
                SELECT
                    cp.id AS patient_id,
                    cp.name AS patient_name,
                    cp.base_clinic_id AS clinic_id,
                    pm.today_dt,
                    pm.min_sessions,
                    pm.interval_days,
                    pm.include_day1
                FROM clinic_patient cp
                CROSS JOIN Params pm
                JOIN clinic_clinic cc
                    ON cp.base_clinic_id = cc.id
                WHERE cp.active = TRUE
                  AND COALESCE(cc.is_closed, FALSE) = FALSE
                  AND cp.enroll_date >= pm.cutoff_dt
                  {pat_filter}
            ),
            EnrollmentSummary AS (
                SELECT
                    pe.patient_id,
                    MIN(pe.enrollment_date) AS enrollment_date,
                    SUM(COALESCE(pe.total_sessions, 0))::INTEGER AS total_enrolled_sessions
                FROM patient_enrollment pe
                JOIN Patients p
                    ON pe.patient_id = p.patient_id
                WHERE COALESCE(pe.active, TRUE) = TRUE
                  AND COALESCE(pe.total_sessions, 0) > 0
                  AND pe.enrollment_date <= p.today_dt
                GROUP BY pe.patient_id, p.min_sessions
                HAVING SUM(COALESCE(pe.total_sessions, 0)) >= p.min_sessions
            ),
            DueToday AS (
                SELECT
                    p.patient_id,
                    p.patient_name,
                    p.clinic_id,
                    p.today_dt,
                    es.enrollment_date,
                    es.total_enrolled_sessions,
                    (p.today_dt - es.enrollment_date + 1) AS current_therapy_day
                FROM Patients p
                JOIN EnrollmentSummary es
                    ON p.patient_id = es.patient_id
                WHERE (p.today_dt - es.enrollment_date + 1) >= 1
                  AND (p.today_dt - es.enrollment_date + 1) <= es.total_enrolled_sessions
                  AND (
                      (p.include_day1 AND (p.today_dt - es.enrollment_date + 1) = 1)
                      OR MOD((p.today_dt - es.enrollment_date + 1), p.interval_days) = 0
                  )
            ),
            AssignedCS AS (
                SELECT DISTINCT ON (pct.patient_id)
                    pct.patient_id,
                    pct.doctor_id AS cs_user_id
                FROM patient_case_taking pct
                JOIN DueToday dt
                    ON pct.patient_id = dt.patient_id
                WHERE pct.active = TRUE
                ORDER BY
                    pct.patient_id,
                    pct.case_taking_date DESC NULLS LAST,
                    pct.id DESC
            ),
            CompletedToday AS (
                SELECT DISTINCT
                    pdf.patient_id
                FROM patient_daily_followup pdf
                JOIN DueToday dt
                    ON pdf.patient_id = dt.patient_id
                JOIN AssignedCS acs
                    ON pdf.patient_id = acs.patient_id
                   AND pdf.doctor_id = acs.cs_user_id
                WHERE pdf.active = TRUE
                  AND pdf.followup_date = dt.today_dt
            )
            SELECT
                dt.patient_id,
                dt.patient_name,
                dt.clinic_id,
                dt.current_therapy_day
            FROM DueToday dt
            LEFT JOIN CompletedToday ct
                ON dt.patient_id = ct.patient_id
            WHERE ct.patient_id IS NULL
        """

        self.env.cr.execute(sql, params)
        rows = self.env.cr.fetchall()

        desired = {}
        for pid, p_name, cid, therapy_day in rows:
            desired[pid] = {
                "tile_id": tile.id,
                "res_model": "clinic.patient",
                "res_id": pid,
                "patient_id": pid,
                "clinic_id": cid or False,
                "due_milestone": int(therapy_day or 0),
                "uploaded_count": 0,
                "reached_count": 1,
                "name": f"{p_name} (Day {int(therapy_day or 0)})",
                "last_synced": now_dt,
                "active": True,
            }

        ex_dom = [("tile_id", "=", tile.id), ("res_model", "=", "clinic.patient")]
        if patient_ids is not None:
            ex_dom.append(("patient_id", "in", [int(i) for i in patient_ids if i]))
        existing_recs = self.sudo().with_context(active_test=False).search(ex_dom)
        existing_map = {rec.res_id: rec for rec in existing_recs}

        to_archive = existing_recs.browse()
        for rid, rec in existing_map.items():
            target = desired.pop(rid, None)
            if target:
                rec.write(target)
            elif rec.active:
                to_archive |= rec

        if to_archive:
            to_archive.write({"active": False, "due_milestone": 0, "last_synced": now_dt})
        if desired:
            self.sudo().create(list(desired.values()))


    def _sync_cs_walking_test_rule(self, tile, patient_ids=None):
        """CS-only dynamic rule driven by ir.config_parameter:
        - my_workspace.cs_wt_interval_days (default: 10)
        - my_workspace.cs_wt_cutoff_date (default: 2026-11-20)
        First active walking test is Day 0. Generates milestones every N days up to
        today (Due Today & Overdue). Auto-clears when the latest active case_taking
        doctor logs an active patient_daily_followup on the exact milestone date.
        """
        from datetime import date, datetime
        import pytz

        ICP = self.env["ir.config_parameter"].sudo()
        try:
            interval_days = max(1, int(ICP.get_param("my_workspace.cs_wt_interval_days", "10")))
        except (TypeError, ValueError):
            interval_days = 10
        cutoff_str = (ICP.get_param("my_workspace.cs_wt_cutoff_date", "2026-11-20") or "2026-11-20").strip()
        try:
            cutoff_date = date.fromisoformat(cutoff_str)
        except ValueError:
            cutoff_date = date(2026, 11, 20)

        today_ist = datetime.now(pytz.timezone("Asia/Kolkata")).date()
        now_dt = fields.Datetime.now()

        params = [today_ist, cutoff_date, interval_days]
        pat_filter = ""
        if patient_ids:
            pids = [int(x) for x in patient_ids if x]
            if not pids:
                return
            pat_filter = "AND cp.id = ANY(%s)"
            params.append(pids)

        sql = f"""
            WITH Params AS (
                SELECT
                    %s::DATE AS today_dt,
                    %s::DATE AS cutoff_dt,
                    %s::INTEGER AS interval_days
            ),
            TargetRegistrations AS (
                SELECT
                    cp.id AS patient_id,
                    cp.name AS patient_name,
                    cp.base_clinic_id AS clinic_id,
                    pm.today_dt,
                    pm.interval_days
                FROM clinic_patient cp
                CROSS JOIN Params pm
                JOIN clinic_clinic cc
                    ON cp.base_clinic_id = cc.id
                WHERE cp.active = TRUE
                  AND COALESCE(cc.is_closed, FALSE) = FALSE
                  AND cp.enroll_date >= pm.cutoff_dt
                  AND cp.enroll_date <= pm.today_dt
                  AND REGEXP_REPLACE(
                        LOWER(COALESCE(cp.treatment_status::TEXT, '')),
                        '[^a-z0-9]', '', 'g'
                      ) <> 'leftwithoutconsultation'
                  {pat_filter}
            ),
            CaseTakingDone AS (
                SELECT DISTINCT ON (pct.patient_id)
                    pct.patient_id,
                    pct.doctor_id AS cs_user_id
                FROM patient_case_taking pct
                JOIN TargetRegistrations tr
                    ON pct.patient_id = tr.patient_id
                WHERE pct.active = TRUE
                ORDER BY
                    pct.patient_id,
                    pct.case_taking_date DESC NULLS LAST,
                    pct.id DESC
            ),
            WalkingTestBase AS (
                SELECT
                    wt.patient_id,
                    MIN(wt.walking_test_date::DATE) AS walking_test_date
                FROM patient_walking_test wt
                JOIN TargetRegistrations tr
                    ON wt.patient_id = tr.patient_id
                WHERE wt.active IS DISTINCT FROM FALSE
                  AND wt.walking_test_date IS NOT NULL
                  AND wt.walking_test_date::DATE <= tr.today_dt
                GROUP BY wt.patient_id
            ),
            PatientFollowUpBase AS (
                SELECT
                    tr.patient_id,
                    tr.patient_name,
                    tr.clinic_id,
                    tr.today_dt,
                    tr.interval_days,
                    ct.cs_user_id,
                    wt.walking_test_date,
                    (tr.today_dt - wt.walking_test_date) AS days_since_wt
                FROM TargetRegistrations tr
                JOIN CaseTakingDone ct
                    ON tr.patient_id = ct.patient_id
                JOIN WalkingTestBase wt
                    ON tr.patient_id = wt.patient_id
                WHERE (tr.today_dt - wt.walking_test_date) >= tr.interval_days
            ),
            FollowUpSchedule AS (
                SELECT
                    pfb.patient_id,
                    pfb.patient_name,
                    pfb.clinic_id,
                    pfb.today_dt,
                    pfb.cs_user_id,
                    gs.followup_day,
                    (pfb.walking_test_date + gs.followup_day) AS followup_due_date
                FROM PatientFollowUpBase pfb
                CROSS JOIN LATERAL GENERATE_SERIES(
                    pfb.interval_days,
                    (pfb.days_since_wt / pfb.interval_days) * pfb.interval_days,
                    pfb.interval_days
                ) AS gs(followup_day)
            ),
            PendingMilestones AS (
                SELECT
                    fs.patient_id,
                    fs.patient_name,
                    fs.clinic_id,
                    fs.followup_day,
                    (fs.today_dt - fs.followup_due_date) AS overdue_days
                FROM FollowUpSchedule fs
                WHERE NOT EXISTS (
                    SELECT 1
                    FROM patient_daily_followup pdf
                    WHERE pdf.patient_id = fs.patient_id
                      AND pdf.doctor_id = fs.cs_user_id
                      AND pdf.active IS DISTINCT FROM FALSE
                      AND pdf.followup_date::DATE = fs.followup_due_date
                )
            )
            SELECT
                patient_id,
                patient_name,
                clinic_id,
                MAX(followup_day) AS latest_due_day,
                MAX(overdue_days) AS max_overdue_days,
                COUNT(*)::INTEGER AS pending_count
            FROM PendingMilestones
            GROUP BY patient_id, patient_name, clinic_id
        """

        self.env.cr.execute(sql, params)
        rows = self.env.cr.fetchall()

        desired = {}
        for pid, p_name, cid, latest_due_day, max_overdue_days, pending_count in rows:
            status_lbl = (
                f"Day {int(latest_due_day)}, {int(max_overdue_days)}d overdue"
                if max_overdue_days and max_overdue_days > 0
                else f"Day {int(latest_due_day)} due today"
            )
            desired[pid] = {
                "tile_id": tile.id,
                "res_model": "clinic.patient",
                "res_id": pid,
                "patient_id": pid,
                "clinic_id": cid or False,
                "due_milestone": int(max_overdue_days or 0),
                "uploaded_count": 0,
                "reached_count": int(pending_count or 1),
                "name": f"{p_name} ({status_lbl})",
                "last_synced": now_dt,
                "active": True,
            }

        ex_dom = [("tile_id", "=", tile.id), ("res_model", "=", "clinic.patient")]
        if patient_ids is not None:
            ex_dom.append(("patient_id", "in", [int(i) for i in patient_ids if i]))
        existing_recs = self.sudo().with_context(active_test=False).search(ex_dom)
        existing_map = {rec.res_id: rec for rec in existing_recs}

        to_archive = existing_recs.browse()
        for rid, rec in existing_map.items():
            target = desired.pop(rid, None)
            if target:
                rec.write(target)
            elif rec.active:
                to_archive |= rec

        if to_archive:
            to_archive.write({"active": False, "due_milestone": 0, "last_synced": now_dt})
        if desired:
            self.sudo().create(list(desired.values()))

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
    rule_min_start_date = fields.Date(
        string="Base Start Date",
        default="2026-12-01",
        help="Ignore records/enrollments before this date (e.g., 2026-12-01).",
    )
    rule_lookback_days = fields.Integer(
        string="Rolling Window (Days)",
        default=0,
        help="If > 0, only include records from the last N days (never earlier than Base Start Date).",
    )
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


class PatientAssessmentRuleHook(models.Model):
    _inherit = "patient.assessment"

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        pids = [p for p in recs.mapped("patient_id.id") if p]
        if pids:
            self.env["workspace.rule.match"].sudo()._refresh_for_patients(
                patient_ids=pids, evidence_model="patient.assessment"
            )
        return recs

    def write(self, vals):
        pids = set(self.mapped("patient_id.id"))
        res = super().write(vals)
        if {"assessment_date", "patient_id"} & set(vals):
            pids.update(self.mapped("patient_id.id"))
            pids = [p for p in pids if p]
            if pids:
                self.env["workspace.rule.match"].sudo()._refresh_for_patients(
                    patient_ids=pids, evidence_model="patient.assessment"
                )
        return res

    def unlink(self):
        pids = [p for p in self.mapped("patient_id.id") if p]
        res = super().unlink()
        if pids:
            self.env["workspace.rule.match"].sudo()._refresh_for_patients(
                patient_ids=pids, evidence_model="patient.assessment"
            )
        return res


class PatientWalkingTestRuleHook(models.Model):
    _inherit = "patient.walking_test"

    def _sync_rs_walking_test(self, extra_pids=None):
        pids = set(extra_pids or [])
        for rec in self:
            if rec.patient_id:
                pids.add(rec.patient_id.id)
        if not pids:
            return
        tiles = self.env["workspace.tile"].sudo().search([
            ("code", "=", "rs_walking_test"),
            ("active", "=", True),
        ])
        Match = self.env["workspace.rule.match"].sudo()
        for tile in tiles:
            try:
                with self.env.cr.savepoint():
                    Match._sync_rs_walking_test_rule(tile, patient_ids=list(pids))
            except Exception:
                _logger.exception("my_workspace walking test sync failed for tile=%s patients=%s", tile.id, list(pids))

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        recs._sync_rs_walking_test()
        return recs

    def write(self, vals):
        old_pids = set(self.mapped("patient_id.id"))
        res = super().write(vals)
        if any(k in vals for k in ("patient_id", "walking_test_date", "active")):
            self._sync_rs_walking_test(extra_pids=old_pids)
        return res

    def unlink(self):
        pids = set(self.mapped("patient_id.id"))
        res = super().unlink()
        if pids:
            tiles = self.env["workspace.tile"].sudo().search([
                ("code", "=", "rs_walking_test"),
                ("active", "=", True),
            ])
            Match = self.env["workspace.rule.match"].sudo()
            for tile in tiles:
                try:
                    with self.env.cr.savepoint():
                        Match._sync_rs_walking_test_rule(tile, patient_ids=list(pids))
                except Exception:
                    _logger.exception("my_workspace walking test unlink sync failed for tile=%s patients=%s", tile.id, list(pids))
        return res


class PatientCaseTakingRuleHook(models.Model):
    _inherit = "patient.case_taking"

    def _sync_cs_case_taking(self, extra_pids=None):
        pids = set(extra_pids or [])
        if self:
            pids.update(self.mapped("patient_id.id"))
        pids.discard(False)
        if not pids:
            return
        tiles = self.env["workspace.tile"].sudo().search([
            ("code", "=", "cs_case_taking_not_done"),
            ("active", "=", True),
        ])
        Match = self.env["workspace.rule.match"].sudo()
        for tile in tiles:
            try:
                with self.env.cr.savepoint():
                    Match._sync_cs_case_taking_rule(tile, patient_ids=list(pids))
            except Exception:
                _logger.exception("my_workspace case_taking sync failed for tile=%s patients=%s", tile.id, list(pids))

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        recs._sync_cs_case_taking()
        return recs

    def write(self, vals):
        old_pids = set(self.mapped("patient_id.id")) if ("patient_id" in vals or "active" in vals) else set()
        res = super().write(vals)
        if "patient_id" in vals or "active" in vals:
            self._sync_cs_case_taking(extra_pids=old_pids)
        return res

    def unlink(self):
        pids = set(self.mapped("patient_id.id"))
        res = super().unlink()
        if pids:
            tiles = self.env["workspace.tile"].sudo().search([
                ("code", "=", "cs_case_taking_not_done"),
                ("active", "=", True),
            ])
            Match = self.env["workspace.rule.match"].sudo()
            for tile in tiles:
                try:
                    with self.env.cr.savepoint():
                        Match._sync_cs_case_taking_rule(tile, patient_ids=list(pids))
                except Exception:
                    _logger.exception("my_workspace case_taking unlink sync failed for tile=%s patients=%s", tile.id, list(pids))
        return res


class ClinicPatientCaseTakingRuleHook(models.Model):
    _inherit = "clinic.patient"

    def _sync_cs_case_taking(self):
        pids = [p.id for p in self if p.id]
        if not pids:
            return
        tiles = self.env["workspace.tile"].sudo().search([
            ("code", "=", "cs_case_taking_not_done"),
            ("active", "=", True),
        ])
        Match = self.env["workspace.rule.match"].sudo()
        for tile in tiles:
            try:
                with self.env.cr.savepoint():
                    Match._sync_cs_case_taking_rule(tile, patient_ids=pids)
            except Exception:
                _logger.exception("my_workspace patient case_taking sync failed for tile=%s patients=%s", tile.id, pids)

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        recs._sync_cs_case_taking()
        return recs

    def write(self, vals):
        res = super().write(vals)
        if any(k in vals for k in ("enroll_date", "treatment_status", "active", "base_clinic_id")):
            self._sync_cs_case_taking()
        return res


def _trigger_cs_followup_sync(env, patient_ids):
    pids = [int(p) for p in set(patient_ids or []) if p]
    if not pids:
        return
    tiles = env["workspace.tile"].sudo().search([
        ("code", "in", ("cs_followup_due", "cs_walking_test_due")),
        ("active", "=", True),
    ])
    Match = env["workspace.rule.match"].sudo()
    for tile in tiles:
        try:
            with env.cr.savepoint():
                if tile.code == "cs_followup_due":
                    Match._sync_cs_followup_rule(tile, patient_ids=pids)
                elif tile.code == "cs_walking_test_due":
                    Match._sync_cs_walking_test_rule(tile, patient_ids=pids)
        except Exception:
            _logger.exception("my_workspace %s sync failed for tile=%s patients=%s", tile.code, tile.id, pids)


class PatientDailyFollowupCSRuleHook(models.Model):
    _inherit = "patient.daily_followup"

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        _trigger_cs_followup_sync(self.env, recs.mapped("patient_id.id"))
        return recs

    def write(self, vals):
        old_pids = set(self.mapped("patient_id.id")) if any(k in vals for k in ("patient_id", "doctor_id", "followup_date", "active")) else set()
        res = super().write(vals)
        if any(k in vals for k in ("patient_id", "doctor_id", "followup_date", "active")):
            _trigger_cs_followup_sync(self.env, old_pids | set(self.mapped("patient_id.id")))
        return res

    def unlink(self):
        pids = set(self.mapped("patient_id.id"))
        res = super().unlink()
        if pids:
            _trigger_cs_followup_sync(self.env, pids)
        return res


class PatientEnrollmentCSFollowupHook(models.Model):
    _inherit = "patient.enrollment"

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        _trigger_cs_followup_sync(self.env, recs.mapped("patient_id.id"))
        return recs

    def write(self, vals):
        old_pids = set(self.mapped("patient_id.id")) if any(k in vals for k in ("patient_id", "enrollment_date", "total_sessions", "active")) else set()
        res = super().write(vals)
        if any(k in vals for k in ("patient_id", "enrollment_date", "total_sessions", "active")):
            _trigger_cs_followup_sync(self.env, old_pids | set(self.mapped("patient_id.id")))
        return res

    def unlink(self):
        pids = set(self.mapped("patient_id.id"))
        res = super().unlink()
        if pids:
            _trigger_cs_followup_sync(self.env, pids)
        return res


class PatientCaseTakingCSFollowupHook(models.Model):
    _inherit = "patient.case_taking"

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        _trigger_cs_followup_sync(self.env, recs.mapped("patient_id.id"))
        return recs

    def write(self, vals):
        old_pids = set(self.mapped("patient_id.id")) if any(k in vals for k in ("patient_id", "doctor_id", "case_taking_date", "active")) else set()
        res = super().write(vals)
        if any(k in vals for k in ("patient_id", "doctor_id", "case_taking_date", "active")):
            _trigger_cs_followup_sync(self.env, old_pids | set(self.mapped("patient_id.id")))
        return res

    def unlink(self):
        pids = set(self.mapped("patient_id.id"))
        res = super().unlink()
        if pids:
            _trigger_cs_followup_sync(self.env, pids)
        return res


def _trigger_cs_wt_sync(env, patient_ids):
    pids = [int(p) for p in set(patient_ids or []) if p]
    if not pids:
        return
    tiles = env["workspace.tile"].sudo().search([
        ("code", "=", "cs_walking_test_due"),
        ("active", "=", True),
    ])
    Match = env["workspace.rule.match"].sudo()
    for tile in tiles:
        try:
            with env.cr.savepoint():
                Match._sync_cs_walking_test_rule(tile, patient_ids=pids)
        except Exception:
            _logger.exception("my_workspace cs_walking_test_due sync failed for tile=%s patients=%s", tile.id, pids)


class PatientWalkingTestCSRuleHook(models.Model):
    _inherit = "patient.walking_test"

    @api.model_create_multi
    def create(self, vals_list):
        recs = super().create(vals_list)
        _trigger_cs_wt_sync(self.env, recs.mapped("patient_id.id"))
        return recs

    def write(self, vals):
        old_pids = set(self.mapped("patient_id.id")) if any(k in vals for k in ("patient_id", "walking_test_date", "active")) else set()
        res = super().write(vals)
        if any(k in vals for k in ("patient_id", "walking_test_date", "active")):
            _trigger_cs_wt_sync(self.env, old_pids | set(self.mapped("patient_id.id")))
        return res

    def unlink(self):
        pids = set(self.mapped("patient_id.id"))
        res = super().unlink()
        if pids:
            _trigger_cs_wt_sync(self.env, pids)
        return res
