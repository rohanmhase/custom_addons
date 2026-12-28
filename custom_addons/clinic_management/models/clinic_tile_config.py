import math
from datetime import timedelta
from markupsafe import escape
from odoo import api, fields, models
from odoo.exceptions import UserError


def _hex_to_rgb(hex_color, fallback=(34, 197, 94)):
    if not hex_color or not isinstance(hex_color, str):
        return fallback
    h = hex_color.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) != 6:
        return fallback
    try:
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return fallback


def _luminance(rgb):
    r, g, b = rgb
    return (0.299 * r + 0.587 * g + 0.114 * b) / 255.0



def _format_formula_html(formula_text):
    """Render 'A / B' or 'A ÷ B' as a clean stacked fraction inside the current tooltip box."""
    raw = (formula_text or "").strip()
    if not raw:
        return ""
    sep = "/" if "/" in raw else ("÷" if "÷" in raw else None)
    if sep:
        num, den = raw.split(sep, 1)
        num_s = num.strip()
        den_s = den.strip()
        suffix = ""
        # Pull trailing multiplier like ") × 100" or "× 100" out to the side of the fraction
        if num_s.startswith("(") and ")" in den_s:
            inner_den, rest = den_s.split(")", 1)
            num_s = num_s[1:].strip()
            den_s = inner_den.strip()
            suffix = rest.strip()
        frac_html = (
            '<div style="display:flex;flex-direction:column;align-items:center;min-width:0;flex:1;">'
            f'<div style="font-size:11.5px;font-weight:600;color:#0f172a;text-align:center;'
            f'line-height:1.35;padding-bottom:4px;white-space:normal;overflow-wrap:break-word;">{escape(num_s)}</div>'
            '<div style="width:100%;height:1.5px;background:#334155;border-radius:2px;"></div>'
            f'<div style="font-size:11.5px;font-weight:600;color:#0f172a;text-align:center;'
            f'line-height:1.35;padding-top:4px;white-space:normal;overflow-wrap:break-word;">{escape(den_s)}</div>'
            '</div>'
        )
        if suffix:
            return (
                '<div style="display:flex;align-items:center;gap:8px;'
                'background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;'
                'padding:8px 10px;margin:4px 0 2px;font-family:Inter,system-ui,sans-serif;box-sizing:border-box;">'
                f'{frac_html}'
                f'<div style="font-size:11.5px;font-weight:700;color:#0f172a;white-space:nowrap;">{escape(suffix)}</div>'
                '</div>'
            )
        return (
            '<div style="display:flex;flex-direction:column;align-items:center;'
            'background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;'
            'padding:8px 10px;margin:4px 0 2px;font-family:Inter,system-ui,sans-serif;box-sizing:border-box;">'
            f'{frac_html}'
            '</div>'
        )
    return (
        '<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;'
        'padding:7px 10px;margin:4px 0 2px;font-size:11.5px;font-weight:600;'
        f'color:#0f172a;line-height:1.35;text-align:center;white-space:normal;overflow-wrap:break-word;">{escape(raw)}</div>'
    )


def _build_zone_style(hex_color, style="pastel", fallback=(34, 197, 94)):
    """Return (bg_css, text_css, border_css) from any user-picked hex color."""
    rgb = _hex_to_rgb(hex_color, fallback)
    r, g, b = rgb
    # Darken for readable foreground text on pastel/light tint
    dark = (max(0, int(r * 0.42)), max(0, int(g * 0.42)), max(0, int(b * 0.42)))
    text_css = f"rgb({dark[0]}, {dark[1]}, {dark[2]})"
    border_css = f"rgba({r}, {g}, {b}, 0.45)"

    if style == "gradient":
        bg_css = f"linear-gradient(135deg, rgba({r}, {g}, {b}, 0.16) 0%, rgba({r}, {g}, {b}, 0.46) 100%)"
        if _luminance(rgb) < 0.25:
            text_css = "#0f172a"
    else:  # pastel
        bg_css = f"rgba({r}, {g}, {b}, 0.18)"
        if _luminance(rgb) < 0.25:
            text_css = "#0f172a"

    return bg_css, text_css, border_css


def _pick_zone_palette(zone, style):
    """Default palettes used for Target & Achieved bar."""
    defaults = {
        "green": "#22c55e",
        "yellow": "#eab308",
        "red": "#ef4444",
    }
    return _build_zone_style(defaults.get(zone, "#94a3b8"), style)

def _format_kpi_zone_tooltip(box):
    """Return a compact 3-row HTML legend for Green / Yellow / Red zones."""
    if not box.enable_color_zones:
        return ""

    def _fmt(v):
        return f"{v:,.2f}".rstrip("0").rstrip(".")

    g_val = box.green_threshold or 0.0
    y_val = box.yellow_threshold or 0.0

    if box.threshold_direction == "higher_better":
        rows = [
            ("Green", f"≥ {_fmt(g_val)}", box.green_color, (34, 197, 94)),
            ("Yellow", f"{_fmt(y_val)} – {_fmt(g_val)}", box.yellow_color, (234, 179, 8)),
            ("Red", f"< {_fmt(y_val)}", box.red_color, (239, 68, 68)),
        ]
    else:
        rows = [
            ("Green", f"≤ {_fmt(g_val)}", box.green_color, (34, 197, 94)),
            ("Yellow", f"{_fmt(g_val)} – {_fmt(y_val)}", box.yellow_color, (234, 179, 8)),
            ("Red", f"> {_fmt(y_val)}", box.red_color, (239, 68, 68)),
        ]

    row_html = []
    for label, cond, hex_c, fb in rows:
        r, g, b = _hex_to_rgb(hex_c, fb)
        row_html.append(
            '<div style="display:flex;align-items:center;justify-content:space-between;gap:12px;">'
            '<span style="display:inline-flex;align-items:center;gap:6px;color:#475569;font-weight:500;">'
            f'<span style="width:6px;height:6px;border-radius:999px;background:rgb({r},{g},{b});flex-shrink:0;"></span>'
            f'{escape(label)}'
            '</span>'
            f'<span style="color:#0f172a;font-weight:600;font-variant-numeric:tabular-nums;white-space:nowrap;">{escape(cond)}</span>'
            '</div>'
        )

    return (
        '<div style="display:flex;flex-direction:column;gap:4px;'
        'margin-top:6px;padding-top:6px;border-top:1px solid #e2e8f0;'
        'font-size:11px;line-height:1.3;">'
        + "".join(row_html)
        + '</div>'
    )




class ClinicTileConfigInherit(models.Model):
    _inherit = "clinic.clinic"

    tile_display_name = fields.Char(
        string="Tile Display Name",
        help="Optional override shown on dashboard tiles (e.g., 'Vashi Knee').",
    )
    display_name_for_tile = fields.Char(
        string="Resolved Tile Name",
        compute="_compute_display_name_for_tile",
    )

    # --- Per-Clinic Target Date Range & Daily Achievable Target ---
    target_start_date = fields.Date(
        string="Target Start Date",
        default=lambda self: self._ist_date().replace(day=1),
    )
    target_end_date = fields.Date(
        string="Target End Date",
        default=lambda self: (
            (self._ist_date().replace(day=28) + timedelta(days=4)).replace(day=1)
            - timedelta(days=1)
        ),
    )
    target_total_days = fields.Integer(
        string="Target Days",
        compute="_compute_daily_target_metrics",
    )
    target_remaining_days = fields.Integer(
        string="Remaining Days",
        compute="_compute_daily_target_metrics",
    )
    daily_target_base = fields.Float(
        string="Base Daily Target",
        compute="_compute_daily_target_metrics",
    )
    daily_achievable_target = fields.Float(
        string="Daily Achievable Target",
        compute="_compute_daily_target_metrics",
    )

    today_achieved = fields.Float(string="Today Achieved", default=0.0)
    gmb_store_code = fields.Char(string="GMB Store Code", help="Matches store_code in Metabase card 126 (e.g. RA-DADAR-01)")
    gmb_rating = fields.Float(string="GMB Rating", digits=(2, 1), default=0.0)
    gmb_review_count = fields.Integer(string="GMB Reviews", default=0)

    target_color_style = fields.Selection(
        [
            ("pastel", "Pastel"),
            ("gradient", "Gradient"),
        ],
        string="Target Color Style",
        default="gradient",
    )
    target_green_threshold = fields.Float(string="Target Green ≥ (%)", default=80.0)
    target_yellow_threshold = fields.Float(string="Target Yellow ≥ (%)", default=50.0)
    target_green_color = fields.Char(string="Target Green Color", default="#22c55e")
    target_yellow_color = fields.Char(string="Target Yellow Color", default="#eab308")
    target_red_color = fields.Char(string="Target Red Color", default="#ef4444")
    target_band_style = fields.Char(compute="_compute_target_styles")
    target_badge_style = fields.Char(compute="_compute_target_styles")
    target_bar_style = fields.Char(compute="_compute_target_styles")
    overall_perf_score = fields.Float(
        string="Overall Performance Score",
        compute="_compute_overall_performance",
        store=True,
        index=True,
    )
    overall_perf_zone = fields.Selection(
        [("red", "Danger (Red)"), ("yellow", "Warning (Yellow)"), ("green", "Healthy (Green)"), ("none", "No Data")],
        string="Performance Zone",
        compute="_compute_overall_performance",
        store=True,
        index=True,
    )
    overall_perf_rank = fields.Integer(
        string="Performance Rank",
        compute="_compute_overall_performance",
        store=True,
        index=True,
        help="1=Red (Danger), 2=Yellow, 3=Green, 4=No Data",
    )
    overall_header_style = fields.Char(compute="_compute_overall_performance", store=True)
    overall_band_style = fields.Char(compute="_compute_overall_performance", store=True)

    kpi_value_ids = fields.One2many(
        "clinic.kpi.value", "clinic_id", string="Tile KPI Boxes"
    )
    dynamic_kpi_html = fields.Html(
        string="Dynamic KPI Grid",
        compute="_compute_dynamic_kpi_html",
        sanitize=False,
    )

    def _get_tile_display_name(self):
        self.ensure_one()
        if self.tile_display_name and self.tile_display_name.strip():
            return self.tile_display_name.strip()
        raw = (self.name or "").strip()
        knee_prefix = "ResearchAyu Knee Expert Clinic,"
        spine_prefix = "ResearchAyu Spine Expert Clinic,"
        if raw.startswith(knee_prefix):
            return f"{raw[len(knee_prefix):].strip()} Knee"
        if raw.startswith(spine_prefix):
            return f"{raw[len(spine_prefix):].strip()} Spine"
        if "," in raw:
            part1, part2 = raw.split(",", 1)
            return f"{part2.strip().title()} {part1.strip().title()}"
        return raw


    @api.model
    def _maybe_trigger_metabase_refresh(self, cooldown_sec=120):
        """Queue a single non-blocking Metabase refresh if data is stale."""
        # Fast exit during install/tests or cron itself
        if self.env.context.get("skip_metabase_auto_refresh"):
            return
        # Non-blocking txn lock stops thundering-herd refreshes
        self.env.cr.execute("SELECT pg_try_advisory_xact_lock(719283741)")
        if not self.env.cr.fetchone()[0]:
            return
        ICP = self.env["ir.config_parameter"].sudo()
        now_ts = int(__import__("time").time())
        last_ts = int(ICP.get_param("clinic_management.metabase_last_auto_trigger", "0") or 0)
        if now_ts - last_ts < cooldown_sec:
            return
        cron = self.env.ref("clinic_management.ir_cron_sync_clinic_performance", raise_if_not_found=False)
        if not cron:
            return
        ICP.set_param("clinic_management.metabase_last_auto_trigger", str(now_ts))
        cron.sudo()._trigger()

    @api.model
    def _reconcile_all_kpi_boxes_safe(self):
        """Reconcile all active KPI boxes in background without failing the cron."""
        self.env.cr.execute("SELECT pg_try_advisory_lock(719283742)")
        if not self.env.cr.fetchone()[0]:
            return
        try:
            boxes = self.env["clinic.kpi.box"].sudo().search([("active", "=", True)])
            if boxes:
                boxes.with_context(skip_metabase_auto_refresh=True).action_reconcile_from_metabase()
        finally:
            self.env.cr.execute("SELECT pg_advisory_unlock(719283742)")

    # @api.model
    # def web_search_read(self, domain, specification, offset=0, limit=None, order=None, count_limit=None):
    #     self._maybe_trigger_metabase_refresh()
    #     return super().web_search_read(
    #         domain, specification, offset=offset, limit=limit, order=order, count_limit=count_limit
    #     )
    #
    # def _compute_today_achieved(self):
    #     today = self._ist_date()
    #     totals = self._get_achieved_for_range(today, today + timedelta(days=1))
    #     for rec in self:
    #         rec.today_achieved = totals.get(rec.id, 0.0)

    @api.depends("name", "tile_display_name")
    def _compute_display_name_for_tile(self):
        for rec in self:
            rec.display_name_for_tile = rec._get_tile_display_name()

    @api.depends("monthly_target", "monthly_achieved", "target_start_date", "target_end_date")
    def _compute_daily_target_metrics(self):
        today = self._ist_date()
        for rec in self:
            start, end = rec._get_clinic_target_range()
            total_days = max(1, (end - start).days + 1)
            if today < start:
                rem_days = total_days
            elif today > end:
                rem_days = 0
            else:
                rem_days = (end - today).days + 1

            target = rec.monthly_target or 0.0
            achieved = rec.monthly_achieved or 0.0
            remaining_amt = max(0.0, target - achieved)

            rec.target_total_days = total_days
            rec.target_remaining_days = rem_days
            rec.daily_target_base = round(target / total_days, 2) if target > 0 else 0.0
            if remaining_amt <= 0 or target <= 0:
                rec.daily_achievable_target = 0.0
            elif rem_days > 0:
                rec.daily_achievable_target = round(remaining_amt / rem_days, 2)
            else:
                rec.daily_achievable_target = round(remaining_amt, 2)

    @api.depends(
        "target_pct",
        "monthly_target",
        "target_color_style",
        "target_green_threshold",
        "target_yellow_threshold",
        "target_green_color",
        "target_yellow_color",
        "target_red_color",
    )
    def _compute_target_styles(self):
        for rec in self:
            pct = rec.target_pct or 0
            style = rec.target_color_style or "gradient"
            if (rec.monthly_target or 0.0) <= 0:
                rec.target_band_style = "background: #ffffff; border-bottom: 1px solid #e2e8f0;"
                rec.target_badge_style = "font-size: 11px; font-weight: 600; color: #64748b; background: #f1f5f9; border-radius: 4px; padding: 1px 6px;"
                rec.target_bar_style = f"width: {pct}%; background: #cbd5e1; border-radius: 999px;"
                continue

            if pct >= (rec.target_green_threshold or 0.0):
                hex_c, fb = rec.target_green_color, (34, 197, 94)
            elif pct >= (rec.target_yellow_threshold or 0.0):
                hex_c, fb = rec.target_yellow_color, (234, 179, 8)
            else:
                hex_c, fb = rec.target_red_color, (239, 68, 68)

            r, g, b = _hex_to_rgb(hex_c, fb)
            bg, fg, brd = _build_zone_style(hex_c, style, fb)
            dark_bar = f"rgb({max(0, int(r * 0.8))}, {max(0, int(g * 0.8))}, {max(0, int(b * 0.8))})"
            solid_bar = f"rgb({r}, {g}, {b})"
            bar_bg = f"linear-gradient(90deg, {dark_bar} 0%, {solid_bar} 100%)" if style == "gradient" else solid_bar

            rec.target_band_style = f"background: {bg}; border-bottom: 1px solid {brd}; border-left: 3px solid {solid_bar};"
            rec.target_badge_style = f"font-size: 11px; font-weight: 700; color: {fg}; background: {bg}; border: 1px solid {brd}; border-radius: 4px; padding: 1px 6px;"
            rec.target_bar_style = f"width: {pct}%; background: {bar_bg}; border-radius: 999px;"

    # @api.depends(
    #     "kpi_value_ids",
    #     "kpi_value_ids.value",
    #     "kpi_value_ids.box_id.name",
    #     "kpi_value_ids.box_id.active",
    #     "kpi_value_ids.box_id.sequence",
    #     "kpi_value_ids.box_id.display_format",
    #     "kpi_value_ids.box_id.enable_color_zones",
    #     "kpi_value_ids.box_id.threshold_direction",
    #     "kpi_value_ids.box_id.green_threshold",
    #     "kpi_value_ids.box_id.yellow_threshold",
    #     "kpi_value_ids.box_id.green_color",
    #     "kpi_value_ids.box_id.yellow_color",
    #     "kpi_value_ids.box_id.red_color",
    #     "kpi_value_ids.box_id.color_scope",
    #     "kpi_value_ids.box_id.color_style",
    # )
    @api.depends(
        "kpi_value_ids.value",
        "kpi_value_ids.box_id.active",
        "kpi_value_ids.box_id.enable_color_zones",
        "kpi_value_ids.box_id.threshold_direction",
        "kpi_value_ids.box_id.green_threshold",
        "kpi_value_ids.box_id.yellow_threshold",
        "kpi_value_ids.box_id.weightage",
        "target_color_style",
        "target_green_threshold",
        "target_yellow_threshold",
        "target_green_color",
        "target_yellow_color",
        "target_red_color",
    )
    def _compute_overall_performance(self):
        neutral_hdr = "background: #f8fafc; border-bottom: 1px solid #e2e8f0;"
        neutral_band = neutral_hdr
        for rec in self:
            weighted_sum = 0.0
            total_weight = 0.0
            for v in rec.kpi_value_ids:
                box = v.box_id
                w = box.weightage or 0.0
                if not box.active or not box.enable_color_zones or w <= 0:
                    continue
                num = v.value or 0.0
                if box.threshold_direction == "lower_better":
                    score = 100.0 if num <= box.green_threshold else (50.0 if num <= box.yellow_threshold else 0.0)
                else:
                    score = 100.0 if num >= box.green_threshold else (50.0 if num >= box.yellow_threshold else 0.0)
                weighted_sum += score * w
                total_weight += w

            if total_weight <= 0:
                rec.overall_perf_score = 0.0
                rec.overall_perf_zone = "none"
                rec.overall_perf_rank = 4
                rec.overall_header_style = neutral_hdr
                rec.overall_band_style = neutral_band
                continue

            overall = round(weighted_sum / total_weight, 1)
            rec.overall_perf_score = overall
            g_thr = rec.target_green_threshold or 80.0
            y_thr = rec.target_yellow_threshold or 50.0
            if overall >= g_thr:
                hex_c, fb = rec.target_green_color, (34, 197, 94)
                rec.overall_perf_zone = "green"
                rec.overall_perf_rank = 3
            elif overall >= y_thr:
                hex_c, fb = rec.target_yellow_color, (234, 179, 8)
                rec.overall_perf_zone = "yellow"
                rec.overall_perf_rank = 2
            else:
                hex_c, fb = rec.target_red_color, (239, 68, 68)
                rec.overall_perf_zone = "red"
                rec.overall_perf_rank = 1

            r, g, b = _hex_to_rgb(hex_c, fb)
            bg, _fg, brd = _build_zone_style(hex_c, rec.target_color_style or "pastel", fb)
            rec.overall_header_style = (
                f"background: {bg}; border-bottom: 1px solid {brd};"
            )
            rec.overall_band_style = (
                f"background: {bg}; border-bottom: 1px solid {brd};"
            )

    def _compute_dynamic_kpi_html(self):
        active_boxes = self.env["clinic.kpi.box"].sudo().search(
            [("active", "=", True)], order="sequence, id"
        )
        if not active_boxes:
            for rec in self:
                rec.dynamic_kpi_html = False
            return
        items = list(active_boxes)
        # Outside `for rec in self:` — 0 extra SQL queries
        zone_tooltip_by_box = {
            box.id: _format_kpi_zone_tooltip(box)
            for box in items
        }

        cols = 1 if len(items) == 1 else 2
        for rec in self:
            val_map = {v.box_id.id: v for v in rec.kpi_value_ids if v.box_id.active}
            # items = list(active_boxes)
            # cols = 1 if len(items) == 1 else 2
            cells = []
            for idx, box in enumerate(items):
                v = val_map.get(box.id)
                fmt = box.display_format
                num = (v.value or 0.0) if v else 0.0
                if fmt == "percent":
                    disp = f"{num:.2f}%" if num % 1 else f"{int(num)}%"
                elif fmt == "currency":
                    frac = num - math.floor(num)
                    disp_num = math.ceil(num) if frac > 0.5 else math.floor(num)
                    disp = f"₹{int(disp_num):,}"
                else:
                    disp = f"{num:,.2f}" if num % 1 else f"{int(num):,}"

                border_r = "border-right: 1px solid #f1f5f9;" if cols == 2 and idx % 2 == 0 else ""
                border_t = "border-top: 1px solid #f1f5f9;" if idx >= cols else ""
                # If odd total count, stretch last row across both columns cleanly
                span_css = "grid-column: span 2;" if cols == 2 and len(items) % 2 == 1 and idx == len(items) - 1 else ""
                cell_bg = "#ffffff"
                left_bar = ""
                label_style = (
                    "font-size: 11.5px; font-weight: 500; color: #64748b; "
                    "line-height: 1.25; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;"
                )
                num_style = (
                    "font-size: 13px; font-weight: 600; color: #0f172a; "
                    "font-variant-numeric: tabular-nums; white-space: nowrap;"
                )

                if box.enable_color_zones and num is not None:
                    if box.threshold_direction == "lower_better":
                        if num <= box.green_threshold:
                            hex_c, fb = box.green_color, (34, 197, 94)
                        elif num <= box.yellow_threshold:
                            hex_c, fb = box.yellow_color, (234, 179, 8)
                        else:
                            hex_c, fb = box.red_color, (239, 68, 68)
                    else:
                        if num >= box.green_threshold:
                            hex_c, fb = box.green_color, (34, 197, 94)
                        elif num >= box.yellow_threshold:
                            hex_c, fb = box.yellow_color, (234, 179, 8)
                        else:
                            hex_c, fb = box.red_color, (239, 68, 68)

                    r, g, b = _hex_to_rgb(hex_c, fb)
                    bg, fg, brd = _build_zone_style(hex_c, box.color_style or "pastel", fb)
                    if box.color_scope == "box":
                        # Subtle wash + crisp status edge instead of loud solid fill
                        cell_bg = bg if box.color_style == "gradient" else f"rgba({r}, {g}, {b}, 0.08)"
                        left_bar = f"box-shadow: inset 3px 0 0 rgb({r}, {g}, {b});"
                        label_style = (
                            f"font-size: 11.5px; font-weight: 500; color: {fg}; opacity: 0.9; "
                            f"line-height: 1.25; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;"
                        )
                        num_style = (
                            f"font-size: 13px; font-weight: 700; color: {fg}; "
                            f"font-variant-numeric: tabular-nums; white-space: nowrap;"
                        )
                    elif box.color_scope == "number_box":
                        num_style = (
                            f"font-size: 12.5px; font-weight: 700; color: {fg}; "
                            f"background: {bg}; border: 1px solid {brd}; "
                            f"border-radius: 6px; padding: 2px 7px; line-height: 1.2; "
                            f"font-variant-numeric: tabular-nums; white-space: nowrap;"
                        )
                    else:
                        label_style = (
                            f"font-size: 11.5px; font-weight: 600; color: {fg}; "
                            f"line-height: 1.25; white-space: nowrap; overflow: hidden; text-overflow: ellipsis;"
                        )
                        num_style = (
                            f"font-size: 13px; font-weight: 700; color: {fg}; "
                            f"font-variant-numeric: tabular-nums; white-space: nowrap;"
                        )

                formula_txt = (box.formula or "").strip()
                desc_txt = (box.description or "").strip()
                zone_tip = zone_tooltip_by_box.get(box.id, "")
                info_html = ""
                if formula_txt or desc_txt or zone_tip:
                    tip_parts = []
                    if formula_txt:
                        tip_parts.append(
                            f'<span style="display:block;font-size:9.5px;font-weight:700;'
                            f'letter-spacing:0.06em;text-transform:uppercase;color:#64748b;'
                            f'margin-bottom:2px;">Formula</span>{_format_formula_html(formula_txt)}'
                        )
                    if desc_txt:
                        tip_parts.append(f'<span>{escape(desc_txt)}</span>')
                    if zone_tip:
                        tip_parts.append(zone_tip)

                    info_html = (
                        '<span class="ra-kpi-info" tabindex="0" '
                        '<span class="ra-kpi-info" tabindex="0" '
                        'onclick="event.stopPropagation(); this.focus();">!'
                        f'<span class="ra-kpi-tip{"" if (cols == 1 or idx % cols == 0) else " ra-kpi-tip-right"}" '
                        f'style="display:none;">{"".join(tip_parts)}</span>'
                        '</span>'
                    )

                cells.append(
                    f'<div style="display:flex;align-items:center;justify-content:space-between;gap:8px;'
                    f'padding:8px 12px;min-width:0;background:{cell_bg};{left_bar}{border_r}{border_t}{span_css}">'
                    f'<span style="display:inline-flex;align-items:center;min-width:0;">'
                    f'{info_html}'
                    f'<span style="{label_style}" title="{escape(box.name)}">{escape(box.name)}</span>'
                    f'</span>'
                    f'<span style="{num_style}" title="{escape(disp)}">{escape(disp)}</span>'
                    f'</div>'
                )

            rec.dynamic_kpi_html = (
                f'<div style="display:grid;grid-template-columns:repeat({cols}, minmax(0, 1fr));'
                f'background:#ffffff;">'
                + "".join(cells)
                + "</div>"
            )


class ClinicKpiBox(models.Model):
    _name = "clinic.kpi.box"
    _description = "Dynamic Clinic KPI Box"
    _order = "sequence, id"

    name = fields.Char(string="Box Label", required=True, help="e.g. PPC, NPC, Recovery")
    sequence = fields.Integer(default=10)
    weightage = fields.Float(
        string="Performance Weightage",
        default=1.0,
        help="Weight used to compute the clinic overall performance color (0 excludes it).",
    )
    formula = fields.Char(string="Formula", help="Shown when hovering or clicking the ! icon on the tile.")
    description = fields.Char(string="Description", help="Short explanation shown under the formula.")
    active = fields.Boolean(default=True)
    metabase_question_id = fields.Integer(
        string="Metabase Question ID",
        required=True,
        help="Question ID in Metabase whose result reconciles this box.",
    )
    metabase_clinic_col = fields.Char(
        string="Clinic Column Name",
        default="Clinic Name",
        required=True,
        help="Exact column header in Metabase used to match the clinic.",
    )
    use_date_filter = fields.Boolean(
        string="Use Month-to-Date Filter",
        default=True,
        help="When enabled, passes current month start_date/end_date to Metabase. Disable for all-time cards like Retention.",
    )
    metabase_value_col = fields.Char(
        string="Value Column Name",
        required=True,
        help="Exact column header in Metabase to display (e.g. '20-40 Ext %').",
    )
    display_format = fields.Selection(
        [
            ("number", "Number"),
            ("percent", "Percentage (%)"),
            ("currency", "Currency (₹)"),
        ],
        default="number",
        required=True,
    )

    # --- Customizable Green / Yellow / Red Zones & Color Pickers ---
    enable_color_zones = fields.Boolean(string="Enable Color Zones", default=False)
    threshold_direction = fields.Selection(
        [
            ("higher_better", "Higher is Better"),
            ("lower_better", "Lower is Better"),
        ],
        string="Direction",
        default="higher_better",
    )
    green_threshold = fields.Float(string="Green Threshold", default=0.0)
    yellow_threshold = fields.Float(string="Yellow Threshold", default=0.0)
    green_color = fields.Char(string="Green Color", default="#22c55e")
    yellow_color = fields.Char(string="Yellow Color", default="#eab308")
    red_color = fields.Char(string="Red Color", default="#ef4444")
    color_scope = fields.Selection(
        [
            ("number", "Number Only"),
            ("box", "Entire Box"),
        ("number_box", "Box around number"),
    ],
        string="Apply Color To",
        default="number",
    )
    color_style = fields.Selection(
        [
            ("pastel", "Pastel"),
            ("gradient", "Gradient"),
        ],
        string="Color Style",
        default="pastel",
    )
    color_preview_html = fields.Html(
        string="Zone Preview",
        compute="_compute_color_preview_html",
        sanitize=False,
    )

    last_synced_at = fields.Datetime(string="Last Reconciled", readonly=True)

    @api.depends(
        "name",
        "enable_color_zones",
        "green_color",
        "yellow_color",
        "red_color",
        "color_scope",
        "color_style",
        "green_threshold",
        "yellow_threshold",
        "threshold_direction",
    )
    def _compute_color_preview_html(self):
        for rec in self:
            if not rec.enable_color_zones:
                rec.color_preview_html = '<span style="color:#64748b;font-size:12px;">Enable Color Zones to preview custom colors.</span>'
                continue
            def _fmt(v):
                return f"{v:,.2f}".rstrip("0").rstrip(".")

            g_val = rec.green_threshold or 0.0
            y_val = rec.yellow_threshold or 0.0
            if rec.threshold_direction == "higher_better":
                green_cond = f"> {_fmt(g_val)} (≥ {_fmt(g_val)})"
                yellow_cond = f"{_fmt(y_val)} – {_fmt(g_val)}"
                red_cond = f"< {_fmt(y_val)}"
            else:
                green_cond = f"≤ {_fmt(g_val)}"
                yellow_cond = f"{_fmt(g_val)} – {_fmt(y_val)}"
                red_cond = f"> {_fmt(y_val)}"

            items = [
                ("Green Zone", green_cond, rec.green_color, (34, 197, 94)),
                ("Yellow Zone", yellow_cond, rec.yellow_color, (234, 179, 8)),
                ("Red Zone", red_cond, rec.red_color, (239, 68, 68)),
            ]
            cards = []
            for label, cond, hex_c, fb in items:
                bg, fg, brd = _build_zone_style(hex_c, rec.color_style or "pastel", fb)
                if rec.color_scope == "box":
                    cards.append(
                        f'<div style="flex:1;min-width:120px;padding:10px 14px;border-radius:8px;background:{bg};border:1px solid {brd};">'
                        f'<div style="font-size:11px;font-weight:600;color:{fg};opacity:0.85;">{escape(rec.name or "KPI")} · {escape(label)}</div>'
                        f'<div style="font-size:15px;font-weight:700;color:{fg};margin-top:2px;">{escape(cond)}</div>'
                        f'</div>'
                    )
                else:
                    cards.append(
                        f'<div style="flex:1;min-width:120px;padding:10px 14px;border-radius:8px;background:#ffffff;border:1px solid #e2e8f0;">'
                        f'<div style="font-size:11px;font-weight:500;color:#64748b;">{escape(rec.name or "KPI")} · {escape(label)}</div>'
                        f'<div style="display:inline-block;margin-top:4px;padding:2px 8px;border-radius:6px;background:{bg};border:1px solid {brd};color:{fg};font-size:13px;font-weight:700;">{escape(cond)}</div>'
                        f'</div>'
                    )
            rec.color_preview_html = '<div style="display:flex;gap:12px;flex-wrap:wrap;margin-top:4px;">' + "".join(cards) + "</div>"

    @staticmethod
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

    def action_reconcile_from_metabase(self):
        connector = self.env["clinic.metabase.config"].sudo().search(
            [("active", "=", True), ("auth_mode", "=", "api_key")], limit=1
        )
        if not connector:
            raise UserError("Configure an active API-Key Metabase Connector under Clinics > Tile Config > Metabase Connector first.")

        Clinic = self.env["clinic.clinic"].sudo()
        KpiVal = self.env["clinic.kpi.value"].sudo()
        all_clinics = Clinic.search([])

        clinics_by_code = {(c.code or "").strip().upper(): c for c in all_clinics if c.code}
        clinics_by_name = {(c.name or "").strip().lower(): c for c in all_clinics if c.name}
        clinics_by_display = {(c._get_tile_display_name() or "").strip().lower(): c for c in all_clinics}

        cache = {}
        now = fields.Datetime.now()
        matched_total = 0

        for box in self.filtered("active"):
            qid = int(box.metabase_question_id)
            ckey = (qid, bool(box.use_date_filter))
            if ckey not in cache:
                cache[ckey] = connector._fetch_card_rows(qid, use_date_filter=bool(box.use_date_filter))
            rows = cache[ckey]

            for row in rows or []:
                if not isinstance(row, dict):
                    continue
                row_ci = {str(k).strip().lower(): v for k, v in row.items()}
                target_col = (box.metabase_clinic_col or "").strip().lower()
                raw_label = str(
                    row_ci.get(target_col)
                    or row_ci.get("clinic name")
                    or row_ci.get("clinic")
                    or row_ci.get("clinic_name")
                    or ""
                ).strip()
                if not raw_label or raw_label.upper() == "GRAND TOTAL":
                    continue
                clinic = (
                    clinics_by_code.get(raw_label.upper())
                    or clinics_by_name.get(raw_label.lower())
                    or clinics_by_display.get(raw_label.lower())
                )
                if not clinic:
                    continue

                num_val = self._to_num(row_ci.get((box.metabase_value_col or '').strip().lower()))
                existing = KpiVal.search(
                    [("clinic_id", "=", clinic.id), ("box_id", "=", box.id)], limit=1
                )
                vals = {
                    "value": num_val,
                    "metabase_raw_label": raw_label,
                    "last_synced_at": now,
                }
                if existing:
                    existing.write(vals)
                else:
                    vals.update({"clinic_id": clinic.id, "box_id": box.id})
                    KpiVal.create(vals)
                matched_total += 1
            box.sudo().write({"last_synced_at": now})

        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "KPI Boxes Reconciled",
                "message": f"Updated {matched_total} clinic KPI value(s) from Metabase.",
                "type": "success",
                "sticky": False,
            },
        }


class ClinicKpiValue(models.Model):
    _name = "clinic.kpi.value"
    _description = "Clinic KPI Box Value"
    _order = "box_sequence, id"

    clinic_id = fields.Many2one("clinic.clinic", required=True, ondelete="cascade")
    box_id = fields.Many2one("clinic.kpi.box", required=True, ondelete="cascade")
    box_sequence = fields.Integer(related="box_id.sequence", store=True)
    box_name = fields.Char(related="box_id.name", readonly=True)
    display_format = fields.Selection(related="box_id.display_format", readonly=True)
    value = fields.Float(string="Reconciled Value")
    metabase_raw_label = fields.Char(string="Matched Metabase Clinic")
    last_synced_at = fields.Datetime(string="Last Reconciled")

    _sql_constraints = [
        (
            "unique_clinic_box",
            "unique(clinic_id, box_id)",
            "Each KPI box can only appear once per clinic.",
        )
    ]
