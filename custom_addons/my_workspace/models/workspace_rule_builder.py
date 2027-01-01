import logging
from datetime import date, datetime

import pytz
from psycopg2 import sql

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

_logger = logging.getLogger(__name__)


class WorkspaceRuleDirty(models.Model):
    """Lightweight queue table for future async rule syncs (Phase 3)."""
    _name = "workspace.rule.dirty"
    _description = "Workspace Rule Dirty Queue"
    _order = "id asc"

    patient_id = fields.Integer(required=True, index=True)
    model_name = fields.Char(required=True, index=True)
    created_at = fields.Datetime(default=fields.Datetime.now, required=True, index=True)


class WorkspaceRuleMatchOwnerExt(models.Model):
    """Add indexed owner_user_id directly on workspace.rule.match."""
    _inherit = "workspace.rule.match"

    owner_user_id = fields.Many2one("res.users", string="Rule Owner", index=True)


class WorkspaceTileRuleBuilder(models.Model):
    _inherit = "workspace.tile"

    rule_mode = fields.Selection(
        [
            ("none", "Disabled (Legacy / Domain)"),
            ("missing_record", "Missing Record (One-Time Gap)"),
            ("recurring_interval", "Recurring Interval (Every N Days)"),
            ("milestone_series", "Milestone Series (Due Today + Overdue)"),
            ("stage_evidence", "Stage Evidence (Dept + Type Independent)"),
        ],
        string="Rule Mode",
        default="none",
        help="Declarative engine mode. Leave as 'Disabled' to keep existing tile behavior unchanged.",
    )

    # 1. Cohort
    rule_cutoff_date = fields.Date(string="Enroll Cutoff Date", default=lambda self: date(2026, 12, 1))
    rule_exclude_statuses = fields.Char(
        string="Exclude Treatment Statuses",
        default="leftwithoutconsultation",
        help="Comma-separated normalized keys (lowercase, alphanumeric only).",
    )
    rule_min_sessions = fields.Integer(string="Min Cumulative Enrolled Sessions", default=0)
    rule_cap_at_total_sessions = fields.Boolean(
        string="Cap Due Day at Total Enrolled Sessions",
        default=False,
        help="Stop generating recurring_interval follow-ups once current day exceeds SUM(total_sessions).",
    )

    # 2. Anchor & Cadence
    rule_anchor_model_id = fields.Many2one("ir.model", string="Anchor Model", ondelete="set null")
    rule_anchor_date_field = fields.Char(string="Anchor Date Field", default="enroll_date")
    rule_anchor_agg = fields.Selection(
        [("min", "First Record (MIN)"), ("max", "Latest Record (MAX)")],
        string="Anchor Aggregation",
        default="min",
    )
    rule_anchor_positive_field = fields.Char(
        string="Anchor Must Have Positive Field",
        help="Optional numeric field on Anchor Model that must be > 0 (e.g. total_sessions).",
    )
    rule_day_zero_mode = fields.Selection(
        [("day_1", "Anchor Date = Day 1"), ("day_0", "Anchor Date = Day 0")],
        string="Day Counter Base",
        default="day_1",
    )
    rule_interval_days = fields.Integer(string="Repeat Interval (Days)", default=3)
    rule_include_day1 = fields.Boolean(string="Include Day 1", default=False)

    # 3. Completion Evidence
    rule_evidence_model_id = fields.Many2one("ir.model", string="Evidence Model", ondelete="set null")
    rule_evidence_date_field = fields.Char(string="Evidence Date Field")
    rule_evidence_match_mode = fields.Selection(
        [
            ("any_active", "Any Active Record Exists"),
            ("today_only", "Record Logged Today (IST)"),
            ("exact_due_date", "Record Logged on Exact Due Date"),
            ("on_or_after_anchor", "Record Logged On/After Anchor Date"),
        ],
        string="Evidence Match Mode",
        default="any_active",
    )
    rule_evidence_require_owner_match = fields.Boolean(string="Require Evidence By Assigned Owner", default=False)
    rule_evidence_user_field = fields.Char(string="Evidence User Field", default="doctor_id")
    rule_evidence_dept_field = fields.Char(
        string="Evidence Dept Field",
        default="department_code",
        help="Field on Evidence Model holding the department code (e.g. department_code).",
    )
    rule_evidence_dept_value = fields.Char(
        string="Evidence Dept Value",
        help="Required department code to clear this tile (e.g. RS, CS, BM).",
    )
    rule_evidence_stage_field = fields.Char(
        string="Evidence Stage/Type Field",
        default="pitching_type",
        help="Field on Evidence Model matched against the active stage (e.g. soft / hard).",
    )

    # 4. Dynamic Owner Resolution
    rule_owner_mode = fields.Selection(
        [
            ("none", "Use Workspace Org Node"),
            ("patient_field", "Field on clinic.patient"),
            ("latest_record", "Latest Active Record in Model"),
        ],
        string="Owner Resolution",
        default="none",
    )
    rule_owner_model_id = fields.Many2one("ir.model", string="Owner Model", ondelete="set null")
    rule_owner_user_field = fields.Char(string="Owner User Field", default="doctor_id")
    rule_owner_order_field = fields.Char(string="Owner Order Date Field", default="case_taking_date")

    # 5. Label Template
    rule_label_template = fields.Char(
        string="Row Label Template",
        default="{patient_name}",
        help="Available tokens: {patient_name}, {day}, {overdue}, {pending_count}",
    )

    @api.constrains(
        "rule_mode",
        "rule_anchor_model_id",
        "rule_anchor_date_field",
        "rule_evidence_model_id",
        "rule_evidence_date_field",
        "rule_evidence_user_field",
        "rule_owner_mode",
        "rule_owner_model_id",
        "rule_owner_user_field",
        "rule_owner_order_field",
        "rule_interval_days",
    )
    def _check_rule_builder_fields(self):
        for rec in self:
            if rec.rule_mode == "none":
                continue
            if rec.rule_interval_days < 1:
                raise ValidationError(_("Repeat Interval (Days) must be at least 1."))

            if rec.rule_anchor_model_id and rec.rule_anchor_date_field:
                model = self.env.get(rec.rule_anchor_model_id.model)
                if model is None or rec.rule_anchor_date_field not in model._fields:
                    raise ValidationError(_("Invalid Anchor Date Field '%s' on model '%s'.") % (
                        rec.rule_anchor_date_field, rec.rule_anchor_model_id.model
                    ))

            if rec.rule_evidence_model_id:
                ev_model = self.env.get(rec.rule_evidence_model_id.model)
                if ev_model is None or "patient_id" not in ev_model._fields:
                    raise ValidationError(_("Evidence Model '%s' must have a patient_id field.") % rec.rule_evidence_model_id.model)
                if rec.rule_evidence_match_mode != "any_active":
                    if not rec.rule_evidence_date_field or rec.rule_evidence_date_field not in ev_model._fields:
                        raise ValidationError(_("Invalid Evidence Date Field '%s' on '%s'.") % (
                            rec.rule_evidence_date_field, rec.rule_evidence_model_id.model
                        ))
                if rec.rule_evidence_require_owner_match and rec.rule_evidence_user_field not in ev_model._fields:
                    raise ValidationError(_("Invalid Evidence User Field '%s' on '%s'.") % (
                        rec.rule_evidence_user_field, rec.rule_evidence_model_id.model
                    ))

            if rec.rule_owner_mode == "patient_field":
                pat = self.env.get("clinic.patient")
                if not rec.rule_owner_user_field or rec.rule_owner_user_field not in pat._fields:
                    raise ValidationError(_("Invalid field '%s' on clinic.patient.") % rec.rule_owner_user_field)
            elif rec.rule_owner_mode == "latest_record" and rec.rule_owner_model_id:
                om = self.env.get(rec.rule_owner_model_id.model)
                if om is None or "patient_id" not in om._fields or rec.rule_owner_user_field not in om._fields:
                    raise ValidationError(_("Invalid Owner Model/User Field configuration."))
                if rec.rule_owner_order_field and rec.rule_owner_order_field not in om._fields:
                    raise ValidationError(_("Invalid Owner Order Date Field '%s'.") % rec.rule_owner_order_field)

    def _evaluate_generic_rule(self, patient_ids=None):
        """Read-only evaluation returning list of dicts for shadow testing and syncing."""
        self.ensure_one()
        if self.rule_mode == "none":
            return []

        if self.rule_mode == "stage_evidence":
            return self._evaluate_stage_evidence_rule(patient_ids=patient_ids)

        today_ist = datetime.now(pytz.timezone("Asia/Kolkata")).date()
        cutoff_dt = self.rule_cutoff_date or date(2026, 12, 1)
        interval_days = max(1, self.rule_interval_days or 1)
        min_sessions = max(0, self.rule_min_sessions or 0)
        excl_statuses = [
            "".join(ch for ch in s.lower() if ch.isalnum())
            for s in (self.rule_exclude_statuses or "").split(",")
            if s.strip()
        ]

        anchor_model_name = self.rule_anchor_model_id.model if self.rule_anchor_model_id else "clinic.patient"
        anchor_model = self.env[anchor_model_name]
        anchor_tbl = sql.Identifier(anchor_model._table)
        anchor_date_col = sql.Identifier(self.rule_anchor_date_field or "enroll_date")
        anchor_agg_sql = sql.SQL("MIN") if self.rule_anchor_agg == "min" else sql.SQL("MAX")
        anchor_active_cond = (
            sql.SQL("COALESCE(a.active, TRUE) = TRUE")
            if "active" in anchor_model._fields
            else sql.SQL("TRUE")
        )

        # Cohort filter
        params = [today_ist, cutoff_dt, interval_days, min_sessions]
        cohort_extra = []
        if excl_statuses:
            cohort_extra.append(
                sql.SQL(
                    "AND REGEXP_REPLACE(LOWER(COALESCE(cp.treatment_status::TEXT, '')), '[^a-z0-9]', '', 'g') <> ALL(%s)"
                )
            )
            params.append(excl_statuses)
        if patient_ids:
            pids = [int(x) for x in patient_ids if x]
            if not pids:
                return []
            cohort_extra.append(sql.SQL("AND cp.id = ANY(%s)"))
            params.append(pids)

        cohort_extra_sql = sql.SQL(" ").join(cohort_extra)

        # Optional min cumulative enrolled sessions
        need_sessions = min_sessions > 0 or bool(self.rule_cap_at_total_sessions)
        if need_sessions:
            enroll_filter_cte = sql.SQL("""
                SessionFilter AS (
                    SELECT
                        pe.patient_id,
                        SUM(COALESCE(pe.total_sessions, 0))::INTEGER AS total_enrolled_sessions
                    FROM patient_enrollment pe
                    JOIN Patients p ON pe.patient_id = p.patient_id
                    WHERE COALESCE(pe.active, TRUE) = TRUE
                      AND COALESCE(pe.total_sessions, 0) > 0
                      AND pe.enrollment_date <= p.today_dt
                    GROUP BY pe.patient_id, p.min_sessions
                    HAVING SUM(COALESCE(pe.total_sessions, 0)) >= p.min_sessions
                ),
            """)
            enroll_join_sql = sql.SQL("JOIN SessionFilter sf ON sf.patient_id = p.patient_id")
        else:
            enroll_filter_cte = sql.SQL("")
            enroll_join_sql = sql.SQL("")

        # Anchor CTE
        if anchor_model_name == "clinic.patient":
            anchor_cte = sql.SQL("""
                AnchorBase AS (
                    SELECT p.patient_id, p.enroll_date AS anchor_dt
                    FROM Patients p
                    WHERE p.enroll_date IS NOT NULL
                      AND p.enroll_date <= p.today_dt
                ),
            """)
        else:
            anchor_cte = sql.SQL("""
                AnchorBase AS (
                    SELECT
                        a.patient_id,
                        {agg}(a.{date_col}::DATE) AS anchor_dt
                    FROM {tbl} a
                    JOIN Patients p ON a.patient_id = p.patient_id
                    WHERE {active_cond}
                      AND a.{date_col} IS NOT NULL
                      AND a.{date_col}::DATE <= p.today_dt
                      {pos_cond}
                    GROUP BY a.patient_id
                ),
            """).format(
                agg=anchor_agg_sql,
                date_col=anchor_date_col,
                tbl=anchor_tbl,
                active_cond=anchor_active_cond,
                pos_cond=(
                    sql.SQL("AND COALESCE(a.{pcol}, 0) > 0").format(
                        pcol=sql.Identifier(self.rule_anchor_positive_field.strip())
                    )
                    if (
                        self.rule_anchor_positive_field
                        and self.rule_anchor_positive_field.strip() in anchor_model._fields
                    )
                    else sql.SQL("")
                ),
            )

        # Owner CTE
        if self.rule_owner_mode == "patient_field" and self.rule_owner_user_field:
            owner_col = sql.Identifier(self.rule_owner_user_field)
            owner_cte = sql.SQL("""
                OwnerBase AS (
                    SELECT cp.id AS patient_id, cp.{col} AS owner_user_id
                    FROM clinic_patient cp
                    JOIN Patients p ON cp.id = p.patient_id
                ),
            """).format(col=owner_col)
        elif self.rule_owner_mode == "latest_record" and self.rule_owner_model_id:
            om = self.env[self.rule_owner_model_id.model]
            o_tbl = sql.Identifier(om._table)
            o_user = sql.Identifier(self.rule_owner_user_field)
            o_active = sql.SQL("COALESCE(o.active, TRUE) = TRUE") if "active" in om._fields else sql.SQL("TRUE")
            if self.rule_owner_order_field and self.rule_owner_order_field in om._fields:
                o_order = sql.SQL("o.{col} DESC NULLS LAST, o.id DESC").format(
                    col=sql.Identifier(self.rule_owner_order_field)
                )
            else:
                o_order = sql.SQL("o.id DESC")
            owner_cte = sql.SQL("""
                OwnerBase AS (
                    SELECT DISTINCT ON (o.patient_id)
                        o.patient_id,
                        o.{ucol} AS owner_user_id
                    FROM {tbl} o
                    JOIN Patients p ON o.patient_id = p.patient_id
                    WHERE {active_cond}
                    ORDER BY o.patient_id, {order_sql}
                ),
            """).format(ucol=o_user, tbl=o_tbl, active_cond=o_active, order_sql=o_order)
        else:
            owner_cte = sql.SQL("""
                OwnerBase AS (
                    SELECT p.patient_id, NULL::INTEGER AS owner_user_id FROM Patients p
                ),
            """)

        # Evidence condition builder
        has_evidence = bool(self.rule_evidence_model_id)
        if has_evidence:
            em = self.env[self.rule_evidence_model_id.model]
            e_tbl = sql.Identifier(em._table)
            e_active = sql.SQL("COALESCE(ev.active, TRUE) = TRUE") if "active" in em._fields else sql.SQL("TRUE")
            e_owner = (
                sql.SQL("AND ev.{ucol} = c.owner_user_id").format(
                    ucol=sql.Identifier(self.rule_evidence_user_field)
                )
                if self.rule_evidence_require_owner_match
                else sql.SQL("")
            )
            e_date_col = sql.Identifier(self.rule_evidence_date_field) if self.rule_evidence_date_field else None
            if self.rule_evidence_match_mode == "today_only" and e_date_col:
                e_date_cond = sql.SQL("AND ev.{dcol}::DATE = c.today_dt").format(dcol=e_date_col)
            elif self.rule_evidence_match_mode == "exact_due_date" and e_date_col:
                e_date_cond = sql.SQL("AND ev.{dcol}::DATE = c.due_dt").format(dcol=e_date_col)
            elif self.rule_evidence_match_mode == "on_or_after_anchor" and e_date_col:
                e_date_cond = sql.SQL("AND ev.{dcol}::DATE >= c.anchor_dt").format(dcol=e_date_col)
            else:
                e_date_cond = sql.SQL("")

            evidence_not_exists = sql.SQL("""
                NOT EXISTS (
                    SELECT 1 FROM {tbl} ev
                    WHERE ev.patient_id = c.patient_id
                      AND {active_cond}
                      {date_cond}
                      {owner_cond}
                )
            """).format(tbl=e_tbl, active_cond=e_active, date_cond=e_date_cond, owner_cond=e_owner)
        else:
            evidence_not_exists = sql.SQL("TRUE")

        day_offset = sql.SQL("1") if self.rule_day_zero_mode == "day_1" else sql.SQL("0")

        if self.rule_mode == "missing_record":
            candidates_sql = sql.SQL("""
                Candidates AS (
                    SELECT
                        p.patient_id,
                        p.patient_name,
                        p.clinic_id,
                        ob.owner_user_id,
                        p.today_dt,
                        ab.anchor_dt,
                        p.today_dt AS due_dt,
                        (p.today_dt - ab.anchor_dt + {day_off})::INTEGER AS current_day,
                        (p.today_dt - ab.anchor_dt)::INTEGER AS overdue_days,
                        1::INTEGER AS pending_count
                    FROM Patients p
                    {enroll_join}
                    JOIN AnchorBase ab ON ab.patient_id = p.patient_id
                    LEFT JOIN OwnerBase ob ON ob.patient_id = p.patient_id
                )
                SELECT c.patient_id, c.patient_name, c.clinic_id, c.owner_user_id,
                       c.current_day, c.overdue_days, c.pending_count
                FROM Candidates c
                WHERE {ev_check}
            """).format(day_off=day_offset, enroll_join=enroll_join_sql, ev_check=evidence_not_exists)

        elif self.rule_mode == "recurring_interval":
            day1_sql = (
                sql.SQL("((p.today_dt - ab.anchor_dt + {day_off}) = 1 OR MOD((p.today_dt - ab.anchor_dt + {day_off}), p.interval_days) = 0)").format(day_off=day_offset)
                if self.rule_include_day1
                else sql.SQL("MOD((p.today_dt - ab.anchor_dt + {day_off}), p.interval_days) = 0").format(day_off=day_offset)
            )
            candidates_sql = sql.SQL("""
                Candidates AS (
                    SELECT
                        p.patient_id,
                        p.patient_name,
                        p.clinic_id,
                        ob.owner_user_id,
                        p.today_dt,
                        ab.anchor_dt,
                        p.today_dt AS due_dt,
                        (p.today_dt - ab.anchor_dt + {day_off})::INTEGER AS current_day,
                        0::INTEGER AS overdue_days,
                        1::INTEGER AS pending_count
                    FROM Patients p
                    {enroll_join}
                    JOIN AnchorBase ab ON ab.patient_id = p.patient_id
                    LEFT JOIN OwnerBase ob ON ob.patient_id = p.patient_id
                    WHERE (p.today_dt - ab.anchor_dt + {day_off}) >= 1
                      {cap_cond}
                      AND {day1_cond}
                )
                SELECT c.patient_id, c.patient_name, c.clinic_id, c.owner_user_id,
                       c.current_day, c.overdue_days, c.pending_count
                FROM Candidates c
                WHERE {ev_check}
            """).format(
                day_off=day_offset,
                enroll_join=enroll_join_sql,
                cap_cond=(
                    sql.SQL("AND (p.today_dt - ab.anchor_dt + {day_off}) <= sf.total_enrolled_sessions").format(day_off=day_offset)
                    if self.rule_cap_at_total_sessions
                    else sql.SQL("")
                ),
                day1_cond=day1_sql,
                ev_check=evidence_not_exists,
            )

        else:  # milestone_series
            candidates_sql = sql.SQL("""
                Candidates AS (
                    SELECT
                        p.patient_id,
                        p.patient_name,
                        p.clinic_id,
                        ob.owner_user_id,
                        p.today_dt,
                        ab.anchor_dt,
                        (ab.anchor_dt + gs.milestone_day) AS due_dt,
                        gs.milestone_day::INTEGER AS current_day,
                        (p.today_dt - (ab.anchor_dt + gs.milestone_day))::INTEGER AS overdue_days
                    FROM Patients p
                    {enroll_join}
                    JOIN AnchorBase ab ON ab.patient_id = p.patient_id
                    JOIN OwnerBase ob ON ob.patient_id = p.patient_id
                    CROSS JOIN LATERAL GENERATE_SERIES(
                        p.interval_days,
                        ((p.today_dt - ab.anchor_dt) / p.interval_days) * p.interval_days,
                        p.interval_days
                    ) AS gs(milestone_day)
                    WHERE (p.today_dt - ab.anchor_dt) >= p.interval_days
                      AND ob.owner_user_id IS NOT NULL
                )
                SELECT
                    c.patient_id,
                    c.patient_name,
                    c.clinic_id,
                    c.owner_user_id,
                    MAX(c.current_day)::INTEGER AS current_day,
                    MAX(c.overdue_days)::INTEGER AS overdue_days,
                    COUNT(*)::INTEGER AS pending_count
                FROM Candidates c
                WHERE {ev_check}
                GROUP BY c.patient_id, c.patient_name, c.clinic_id, c.owner_user_id
            """).format(enroll_join=enroll_join_sql, ev_check=evidence_not_exists)

        full_sql = sql.SQL("""
            WITH Params AS (
                SELECT
                    %s::DATE AS today_dt,
                    %s::DATE AS cutoff_dt,
                    %s::INTEGER AS interval_days,
                    %s::INTEGER AS min_sessions
            ),
            Patients AS (
                SELECT
                    cp.id AS patient_id,
                    cp.name AS patient_name,
                    cp.base_clinic_id AS clinic_id,
                    cp.enroll_date,
                    pm.today_dt,
                    pm.interval_days,
                    pm.min_sessions
                FROM clinic_patient cp
                CROSS JOIN Params pm
                JOIN clinic_clinic cc ON cp.base_clinic_id = cc.id
                WHERE cp.active = TRUE
                  AND COALESCE(cc.is_closed, FALSE) = FALSE
                  AND cp.enroll_date >= pm.cutoff_dt
                  AND cp.enroll_date <= pm.today_dt
                  {cohort_extra}
            ),
            {enroll_cte}
            {anchor_cte}
            {owner_cte}
            {candidates}
        """).format(
            cohort_extra=cohort_extra_sql,
            enroll_cte=enroll_filter_cte,
            anchor_cte=anchor_cte,
            owner_cte=owner_cte,
            candidates=candidates_sql,
        )

        self.env.cr.execute(full_sql, params)
        rows = self.env.cr.fetchall()
        tpl = self.rule_label_template or "{patient_name}"
        out = []
        for pid, p_name, cid, owner_uid, cur_day, overdue_days, pending_cnt in rows:
            try:
                label = tpl.format(
                    patient_name=p_name or "",
                    day=int(cur_day or 0),
                    overdue=int(overdue_days or 0),
                    pending_count=int(pending_cnt or 1),
                )
            except (KeyError, ValueError):
                label = p_name or ""
            out.append({
                "patient_id": pid,
                "clinic_id": cid or False,
                "owner_user_id": owner_uid or False,
                "due_milestone": int(overdue_days if self.rule_mode == "milestone_series" else (cur_day or 0)),
                "reached_count": int(pending_cnt or 1),
                "name": label,
            })
        return out

    def _evaluate_stage_evidence_rule(self, patient_ids=None):
        """Evaluate Soft/Hard Pitch stage independently per department."""
        self.ensure_one()
        cutoff_dt = self.rule_cutoff_date or date(2026, 12, 1)
        ev_model_name = self.rule_evidence_model_id.model if self.rule_evidence_model_id else "patient.pitching"
        ev_model = self.env[ev_model_name]
        ev_tbl = sql.Identifier(ev_model._table)
        dept_col = sql.Identifier((self.rule_evidence_dept_field or "department_code").strip())
        stage_col = sql.Identifier((self.rule_evidence_stage_field or "pitching_type").strip())
        dept_val = (self.rule_evidence_dept_value or "").strip()

        params = [cutoff_dt]
        pat_filter = sql.SQL("")
        if patient_ids is not None:
            pids = [int(i) for i in patient_ids if i]
            if not pids:
                return []
            pat_filter = sql.SQL("AND cp.id = ANY(%s)")
            params.append(pids)

        if dept_val:
            dept_cond = sql.SQL("AND ev.{dept_col} = %s").format(dept_col=dept_col)
            params.append(dept_val)
        else:
            dept_cond = sql.SQL("")

        query = sql.SQL("""
            WITH Staged AS (
                SELECT
                    cp.id AS patient_id,
                    cp.name AS patient_name,
                    cp.base_clinic_id AS clinic_id,
                    cp.remaining_sessions,
                    cp.total_sessions,
                    CASE
                        WHEN cp.remaining_sessions = 1 THEN 'hard'
                        WHEN (cp.total_sessions = 5 AND cp.remaining_sessions = 3)
                          OR (COALESCE(cp.total_sessions, 0) != 5 AND cp.remaining_sessions = 5)
                        THEN 'soft'
                        ELSE NULL
                    END AS stage
                FROM clinic_patient cp
                WHERE cp.active = TRUE
                  AND cp.patient_status = 'active'
                  AND cp.enroll_date >= %s
                  {pat_filter}
            )
            SELECT
                s.patient_id,
                s.patient_name,
                s.clinic_id,
                s.stage,
                s.remaining_sessions
            FROM Staged s
            WHERE s.stage IS NOT NULL
              AND NOT EXISTS (
                  SELECT 1
                  FROM {ev_tbl} ev
                  WHERE ev.patient_id = s.patient_id
                    AND ev.{stage_col} = s.stage
                    {dept_cond}
              )
        """).format(
            pat_filter=pat_filter,
            ev_tbl=ev_tbl,
            stage_col=stage_col,
            dept_cond=dept_cond,
        )

        self.env.cr.execute(query, params)
        out = []
        for pid, p_name, cid, stage, rem in self.env.cr.fetchall():
            stage_lbl = "Hard Pitch" if stage == "hard" else "Soft Pitch"
            out.append({
                "patient_id": pid,
                "clinic_id": cid or False,
                "owner_user_id": False,
                "due_milestone": int(rem or 0),
                "reached_count": 1,
                "name": f"{p_name or ''} ({stage_lbl})",
            })
        return out

    def _sync_generic_rule(self, patient_ids=None):
        """Diff-only sync into workspace.rule.match."""
        self.ensure_one()
        now_dt = fields.Datetime.now()
        Match = self.env["workspace.rule.match"].sudo()
        evaluated = self._evaluate_generic_rule(patient_ids=patient_ids)

        desired = {
            r["patient_id"]: {
                "tile_id": self.id,
                "res_model": "clinic.patient",
                "res_id": r["patient_id"],
                "patient_id": r["patient_id"],
                "clinic_id": r["clinic_id"],
                "owner_user_id": r["owner_user_id"],
                "due_milestone": r["due_milestone"],
                "uploaded_count": 0,
                "reached_count": r["reached_count"],
                "name": r["name"],
                "last_synced": now_dt,
                "active": True,
            }
            for r in evaluated
        }

        ex_dom = [("tile_id", "=", self.id), ("res_model", "=", "clinic.patient")]
        if patient_ids is not None:
            ex_dom.append(("patient_id", "in", [int(i) for i in patient_ids if i]))
        existing_recs = Match.with_context(active_test=False).search(ex_dom)
        to_archive = Match.browse()

        for rec in existing_recs:
            target = desired.pop(rec.res_id, None)
            if target:
                # Diff-only write to minimize PostgreSQL churn
                if (
                    not rec.active
                    or rec.name != target["name"]
                    or rec.clinic_id.id != (target["clinic_id"] or False)
                    or rec.owner_user_id.id != (target["owner_user_id"] or False)
                    or rec.due_milestone != target["due_milestone"]
                    or rec.reached_count != target["reached_count"]
                ):
                    rec.write(target)
            elif rec.active:
                to_archive |= rec

        if to_archive:
            to_archive.write({"active": False, "due_milestone": 0, "last_synced": now_dt})
        if desired:
            Match.create(list(desired.values()))

    def action_preview_generic_rule(self):
        """Dry-run preview button on workspace.tile form."""
        self.ensure_one()
        if self.rule_mode == "none":
            raise UserError(_("Select a Rule Mode first."))
        rows = self._evaluate_generic_rule()
        sample = "\n".join(f"• {r['name']} (patient_id={r['patient_id']})" for r in rows[:10])
        msg = _("Matched %s patient(s).\n\nSample:\n%s") % (len(rows), sample or _("(none)"))
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {"title": _("Rule Preview: %s") % self.name, "message": msg, "sticky": True, "type": "info"},
        }

    def action_sync_generic_rule(self):
        """Manual admin Sync Now button."""
        self.ensure_one()
        if self.rule_mode == "none":
            raise UserError(_("Select a Rule Mode first."))
        self._sync_generic_rule()
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {"title": _("Synced"), "message": _("Rule '%s' synced cleanly.") % self.name, "type": "success"},
        }
