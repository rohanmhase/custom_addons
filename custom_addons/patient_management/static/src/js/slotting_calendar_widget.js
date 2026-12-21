/** @odoo-module **/

import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";
import { Component, useState } from "@odoo/owl";

const WEEKDAYS = [
    { code: "day_mon", label: "Mon", jsDay: 1 },
    { code: "day_tue", label: "Tue", jsDay: 2 },
    { code: "day_wed", label: "Wed", jsDay: 3 },
    { code: "day_thu", label: "Thu", jsDay: 4 },
    { code: "day_fri", label: "Fri", jsDay: 5 },
    { code: "day_sat", label: "Sat", jsDay: 6 },
    { code: "day_sun", label: "Sun", jsDay: 0 },
];

const FREQ_OPTIONS = [
    { key: "everyday", label: "Everyday", unit: "day" },
    { key: "weekly", label: "Weekly", unit: "week" },
    { key: "monthly", label: "Monthly", unit: "month" },
    { key: "yearly", label: "Yearly", unit: "year" },
];

function pad(n) {
    return String(n).padStart(2, "0");
}

function toIso(dt) {
    return `${dt.getFullYear()}-${pad(dt.getMonth() + 1)}-${pad(dt.getDate())}`;
}

function todayDate() {
    const d = new Date();
    d.setHours(0, 0, 0, 0);
    return d;
}

export class SlottingCalendarField extends Component {
    static template = "patient_management.SlottingCalendarField";
    static props = { ...standardFieldProps };

    setup() {
        const now = todayDate();
        this.state = useState({
            viewYear: now.getFullYear(),
            viewMonth: now.getMonth(),
        });
        this.freqOptions = FREQ_OPTIONS;
        this.weekdays = WEEKDAYS;
    }

    get frequency() {
        const f = this.props.record.data.slotting_frequency || "everyday";
        if (["once", "twice", "thrice"].includes(f)) return "weekly";
        if (["once_month", "twice_month", "thrice_month"].includes(f)) return "monthly";
        if (f === "custom") return "weekly";
        return f;
    }

    get currentMeta() {
        return FREQ_OPTIONS.find((o) => o.key === this.frequency) || FREQ_OPTIONS[0];
    }

    get totalSessions() {
        return Math.max(0, parseInt(this.props.record.data.total_sessions || 0, 10));
    }

    get timesPerPeriod() {
        const v = parseInt(this.props.record.data.slotting_times || 1, 10);
        return Number.isNaN(v) || v < 1 ? 1 : v;
    }

    get isReadonly() {
        return this.props.readonly;
    }

    get selectedDates() {
        const raw = this.props.record.data.slotting_dates || "";
        return raw
            .split(",")
            .map((x) => x.trim())
            .filter((x) => /^\d{4}-\d{2}-\d{2}$/.test(x))
            .sort();
    }

    get remainingToPick() {
        return Math.max(0, this.totalSessions - this.selectedDates.length);
    }

    get isFull() {
        return this.totalSessions > 0 && this.selectedDates.length >= this.totalSessions;
    }

    get monthLabel() {
        const dt = new Date(this.state.viewYear, this.state.viewMonth, 1);
        return dt.toLocaleDateString("en-IN", { month: "long", year: "numeric" });
    }

    get calendarCells() {
        const y = this.state.viewYear;
        const m = this.state.viewMonth;
        const firstDay = new Date(y, m, 1);
        const startOffset = (firstDay.getDay() + 6) % 7;
        const daysInMonth = new Date(y, m + 1, 0).getDate();
        const todayIso = toIso(todayDate());
        const selSet = new Set(this.selectedDates);

        const cells = [];
        const makeCell = (dt, outside) => {
            const iso = toIso(dt);
            const isPast = iso < todayIso;
            const active = !isPast && selSet.has(iso);
            const blockedByCap = !active && (this.totalSessions === 0 || this.isFull);
            return {
                key: iso,
                outside,
                day: dt.getDate(),
                iso,
                isPast,
                isToday: iso === todayIso,
                active,
                blocked: isPast || blockedByCap,
            };
        };

        for (let i = startOffset - 1; i >= 0; i--) {
            cells.push(makeCell(new Date(y, m, -i), true));
        }
        for (let day = 1; day <= daysInMonth; day++) {
            cells.push(makeCell(new Date(y, m, day), false));
        }
        const rem = (7 - (cells.length % 7)) % 7;
        for (let i = 1; i <= rem; i++) {
            cells.push(makeCell(new Date(y, m + 1, i), true));
        }
        return cells;
    }

    get summaryText() {
        if (this.totalSessions === 0) {
            return "Add Enrollment Services first to unlock scheduling.";
        }
        const dates = this.selectedDates;
        if (!dates.length) return `0 / ${this.totalSessions} selected`;
        const fmt = (iso) =>
            new Date(`${iso}T00:00:00`).toLocaleDateString("en-IN", { day: "numeric", month: "short" });
        const nice = dates.map(fmt);
        return nice.length <= 6
            ? nice.join(", ")
            : `${nice.slice(0, 5).join(", ")} +${nice.length - 5} more`;
    }

    _syncWeekdaysFromDates(dates) {
        const jsDays = new Set(dates.map((iso) => new Date(`${iso}T00:00:00`).getDay()));
        const updates = { day_everyday: jsDays.size === 7 };
        for (const w of WEEKDAYS) {
            updates[w.code] = jsDays.has(w.jsDay);
        }
        return updates;
    }

    _buildEverydayDates(limit) {
        const out = [];
        const d = todayDate();
        for (let i = 0; i < limit; i++) {
            out.push(toIso(d));
            d.setDate(d.getDate() + 1);
        }
        return out;
    }

    async setFrequency(key) {
        if (this.isReadonly) return;
        const updates = { slotting_frequency: key };
        if (key === "everyday") {
            const dates = this._buildEverydayDates(this.totalSessions);
            updates.slotting_dates = dates.join(",");
            updates.slotting_times = 1;
            Object.assign(updates, this._syncWeekdaysFromDates(dates));
        } else {
            // Trim existing dates strictly to totalSessions if switching modes
            const kept = this.selectedDates.slice(0, this.totalSessions);
            updates.slotting_dates = kept.join(",");
            Object.assign(updates, this._syncWeekdaysFromDates(kept));
        }
        await this.props.record.update(updates);
    }

    async onTimesInput(ev) {
        if (this.isReadonly) return;
        const raw = parseInt(ev.target.value, 10);
        const val = Number.isNaN(raw) || raw < 1 ? 1 : raw;
        const capped = this.totalSessions > 0 ? Math.min(val, this.totalSessions) : val;
        await this.props.record.update({ slotting_times: capped });
    }

    _autoFillSeries(seedDates, mode, limit) {
        const sortedSeed = [...new Set(seedDates)].sort();
        const result = new Set(sortedSeed.slice(0, limit));
        if (!sortedSeed.length || result.size >= limit) {
            return [...result].sort().slice(0, limit);
        }

        const todayIso = toIso(todayDate());
        const parsedSeed = sortedSeed.map((iso) => new Date(`${iso}T00:00:00`));

        if (mode === "weekly") {
            let weekOffset = 1;
            while (result.size < limit && weekOffset < 260) {
                for (const base of parsedSeed) {
                    const next = new Date(base);
                    next.setDate(base.getDate() + weekOffset * 7);
                    const iso = toIso(next);
                    if (iso >= todayIso && result.size < limit) result.add(iso);
                }
                weekOffset += 1;
            }
        } else if (mode === "monthly") {
            let monthOffset = 1;
            while (result.size < limit && monthOffset < 120) {
                for (const base of parsedSeed) {
                    const y = base.getFullYear();
                    const m = base.getMonth() + monthOffset;
                    const desiredDay = base.getDate();
                    const lastDay = new Date(y, m + 1, 0).getDate();
                    const next = new Date(y, m, Math.min(desiredDay, lastDay));
                    const iso = toIso(next);
                    if (iso >= todayIso && result.size < limit) result.add(iso);
                }
                monthOffset += 1;
            }
        } else if (mode === "yearly") {
            let yearOffset = 1;
            while (result.size < limit && yearOffset < 30) {
                for (const base of parsedSeed) {
                    const y = base.getFullYear() + yearOffset;
                    const m = base.getMonth();
                    const lastDay = new Date(y, m + 1, 0).getDate();
                    const next = new Date(y, m, Math.min(base.getDate(), lastDay));
                    const iso = toIso(next);
                    if (iso >= todayIso && result.size < limit) result.add(iso);
                }
                yearOffset += 1;
            }
        }
        return [...result].sort().slice(0, limit);
    }

    async onCellClick(cell) {
        if (this.isReadonly || cell.isPast || this.totalSessions === 0) return;
        if (this.frequency === "everyday") return;

        let dates = [...this.selectedDates];
        const times = this.timesPerPeriod;

        if (dates.includes(cell.iso)) {
            dates = dates.filter((d) => d !== cell.iso);
        } else {
            if (dates.length >= this.totalSessions) {
                return;
            }
            dates.push(cell.iso);
            // Auto-repeat across upcoming periods once the user finishes picking the seed count
            if (dates.length === times && this.totalSessions > times) {
                dates = this._autoFillSeries(dates, this.frequency, this.totalSessions);
            }
        }
        dates.sort();
        dates = dates.slice(0, this.totalSessions);
        await this.props.record.update({
            slotting_dates: dates.join(","),
            ...this._syncWeekdaysFromDates(dates),
        });
    }

    async clearSelection() {
        if (this.isReadonly) return;
        await this.props.record.update({
            slotting_dates: "",
            ...this._syncWeekdaysFromDates([]),
        });
    }

    prevMonth() {
        if (this.state.viewMonth === 0) {
            this.state.viewMonth = 11;
            this.state.viewYear -= 1;
        } else {
            this.state.viewMonth -= 1;
        }
    }

    nextMonth() {
        if (this.state.viewMonth === 11) {
            this.state.viewMonth = 0;
            this.state.viewYear += 1;
        } else {
            this.state.viewMonth += 1;
        }
    }

    goToday() {
        const now = todayDate();
        this.state.viewYear = now.getFullYear();
        this.state.viewMonth = now.getMonth();
    }
}

registry.category("fields").add("slotting_calendar", {
    component: SlottingCalendarField,
    supportedTypes: ["char"],
});
