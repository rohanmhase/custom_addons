/** @odoo-module **/

import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { Component, onWillStart, useState } from "@odoo/owl";

export class MyWorkspaceDashboard extends Component {
    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");

        this.state = useState({
            loading: false,
            rowsLoading: false,
            syncing: false,
            departmentCode: "",
            selectedClinicId: "",
            previewNodeId: "",
            patientStatusFilter: "active",
            statusFilter: "all",
            activeTabCode: "",
            activeTileId: false,
            searchQuery: "",
            bootstrap: {
                user_name: "",
                role_label: "",
                clinic_label: "",
                today_label: "",
                is_admin: false,
                departments: [],
                active_department: false,
                tabs: [],
                tiles: [],
                metabase_cards: [],
            },
            offset: 0,
            pageSize: 50,
            table: {
                columns: [],
                rows: [],
                total: 0,
                done_pct: 0,
            },
            embeddedTab: {
                model: false,
                columns: [],
                rows: [],
                total: 0,
            },
            execMode: false,
            execData: { tiles: [], clinics: [], user_summary: [], overall_pct: 0 },
            execDrill: false,
            transferUsers: [],
        });

        onWillStart(async () => {
            await this.loadBootstrap();
        });
    }

    async loadBootstrap(deptCode = "") {
        this.state.loading = true;
        try {
            const code = deptCode || this.state.departmentCode || false;
            const cid = this.state.selectedClinicId ? parseInt(this.state.selectedClinicId, 10) : false;
            const pid = this.state.previewNodeId ? parseInt(this.state.previewNodeId, 10) : false;
            const ps = this.state.patientStatusFilter || "active";
            const data = await this.orm.call("workspace.tile", "get_workspace_bootstrap", [code, cid, pid, ps]);
            this.state.bootstrap = data;
            this.state.departmentCode = data.active_department ? data.active_department.code : "";

            const firstTab = data.tabs[0];
            if (!data.tabs.some((t) => t.code === this.state.activeTabCode)) {
                this.state.activeTabCode = firstTab ? firstTab.code : "clinic_todo";
            }
            const role = (data.role_label || "").toLowerCase();
            if (["head", "dh", "rm", "cm", "gm", "admin"].includes(role) && !this.state.execMode && !this._execInitDone) {
                this._execInitDone = true;
                await this.openExecutiveView();
                return;
            }
            if (this.state.execMode && this._execInitDone) {
                await this.openExecutiveView();
                return;
            }

            if (data.tiles.length) {
                const stillExists = data.tiles.some((t) => t.id === this.state.activeTileId);
                const nextTileId = stillExists ? this.state.activeTileId : data.tiles[0].id;
                await this.selectTile(nextTileId);
            } else {
                this.state.activeTileId = false;
                this.state.table = { columns: [], rows: [], total: 0 };
            }
        } catch (e) {
            this.notification.add(e.message || "Failed to load workspace.", { type: "danger" });
        } finally {
            this.state.loading = false;
        }
    }

    get activeTile() {
        return this.state.bootstrap.tiles.find((t) => t.id === this.state.activeTileId) || null;
    }

    get activeTab() {
        return this.state.bootstrap.tabs.find((t) => t.code === this.state.activeTabCode) || null;
    }

    get ringOffset() {
        const pct = Math.max(0, Math.min(100, this.state.table.done_pct || 0));
        const circ = 2 * Math.PI * 18;
        return circ - (pct / 100) * circ;
    }

    get filteredRows() {
        const q = (this.state.searchQuery || "").trim().toLowerCase();
        return this.state.table.rows.filter((r) => {
            if (this.state.statusFilter === "pending" && r.is_done) return false;
            if (this.state.statusFilter === "done" && !r.is_done) return false;
            if (!q) return true;
            return r.cells.some((c) => String(c || "").toLowerCase().includes(q));
        });
    }

    setStatusFilter(val) {
        this.state.statusFilter = val;
    }

    async onClinicChange(ev) {
        this.state.selectedClinicId = ev.target.value;
        await this.loadBootstrap(this.state.departmentCode);
    }

    patientStatusClass(val) {
        const key = String(val || "").toLowerCase();
        if (key === "visit") return "ps-visit";
        if (key === "active" || key.includes("therapy")) return "ps-active";
        if (key === "inactive") return "ps-inactive";
        if (key.includes("med")) return "ps-on-medication";
        return "ps-default";
    }

    async onPatientStatusChange(ev) {
        this.state.patientStatusFilter = ev.target.value;
        this.state.offset = 0;
        await this.loadBootstrap(this.state.departmentCode);
        if (this.activeTab && this.activeTab.tab_type === "odoo_action" && this.activeTab.code === "patients") {
            await this.loadEmbeddedTab("patients");
        }
    }

    miniRingOffset(pct) {
        const val = Math.max(0, Math.min(100, pct || 0));
        const circ = 2 * Math.PI * 16;
        return circ - (val / 100) * circ;
    }

    async openExecutiveView() {
        this.state.execMode = true;
        this.state.execDrill = false;
        this.state.rowsLoading = true;
        try {
            const cid = this.state.selectedClinicId ? parseInt(this.state.selectedClinicId, 10) : false;
            const pid = this.state.previewNodeId ? parseInt(this.state.previewNodeId, 10) : false;
            const ps = this.state.patientStatusFilter || "active";
            this.state.execData = await this.orm.call("workspace.tile", "get_executive_accountability", [
                this.state.departmentCode || false,
                cid,
                pid,
                ps,
            ]);
        } catch (e) {
            this.notification.add(e.message || "Failed to load Accountability view.", { type: "danger" });
        } finally {
            this.state.rowsLoading = false;
        }
    }

    async openExecDrilldown(clinicId, tileId) {
        this.state.rowsLoading = true;
        try {
            const pid = this.state.previewNodeId ? parseInt(this.state.previewNodeId, 10) : false;
            const ps = this.state.patientStatusFilter || "active";
            this.state.execDrill = await this.orm.call("workspace.tile", "get_accountability_drilldown", [
                clinicId,
                tileId,
                this.state.departmentCode || false,
                pid,
                ps,
                60,
            ]);
            this.state.transferUsers = await this.orm.call("workspace.tile", "get_transfer_candidates", [
                this.state.departmentCode || false,
            ]);
        } catch (e) {
            this.notification.add(e.message || "Failed to load drill-down.", { type: "danger" });
        } finally {
            this.state.rowsLoading = false;
        }
    }

    closeExecDrilldown() {
        this.state.execDrill = false;
    }

    async onTransferTask(row, ev) {
        ev.stopPropagation();
        const newUserId = ev.target.value;
        if (!newUserId || !this.state.execDrill) return;
        const pid = this.state.previewNodeId ? parseInt(this.state.previewNodeId, 10) : false;
        const res = await this.orm.call("workspace.tile", "transfer_task_owner", [
            this.state.execDrill.tile_id,
            row.id,
            parseInt(newUserId, 10),
            "Transferred from Accountability view",
            pid,
        ]);
        if (res && res.ok) {
            row.owner = res.owner;
            this.notification.add(`Reassigned to ${res.owner}`, { type: "success" });
            await this.openExecDrilldown(this.state.execDrill.clinic_id, this.state.execDrill.tile_id);
        } else {
            this.notification.add((res && res.error) || "Transfer failed.", { type: "danger" });
        }
        ev.target.value = "";
    }

    async openExecRecord(resId) {
        if (!this.state.execDrill || !this.state.execDrill.tile_id) return;
        const act = await this.orm.call("workspace.tile", "open_tile_row_action", [
            this.state.execDrill.tile_id,
            resId,
        ]);
        if (act) await this.action.doAction(act);
    }

    async onPreviewRoleChange(ev) {
        this.state.previewNodeId = ev.target.value;
        this.state.selectedClinicId = "";
        this.state.activeTileId = false;
        this.state.execDrill = false;
        this._execInitDone = false;
        this.state.execMode = false;
        await this.loadBootstrap("");
    }

    async onDepartmentChange(ev) {
        this.state.activeTileId = false;
        this.state.activeTabCode = "";
        await this.loadBootstrap(ev.target.value);
    }

    get filteredEmbeddedRows() {
        const q = (this.state.searchQuery || "").trim().toLowerCase();
        if (!q) return this.state.embeddedTab.rows;
        return this.state.embeddedTab.rows.filter((r) =>
            r.cells.some((c) => String(c || "").toLowerCase().includes(q))
        );
    }

    async loadEmbeddedTab(tabCode) {
        this.state.rowsLoading = true;
        try {
            const cid = this.state.selectedClinicId ? parseInt(this.state.selectedClinicId, 10) : false;
            const pid = this.state.previewNodeId ? parseInt(this.state.previewNodeId, 10) : false;
            const ps = this.state.patientStatusFilter || "active";
            this.state.embeddedTab = await this.orm.call("workspace.tile", "get_embedded_tab_rows", [
                tabCode,
                this.state.departmentCode || false,
                cid,
                80,
                pid,
                ps,
            ]);
        } catch (e) {
            this.notification.add(e.message || "Failed to load tab records.", { type: "danger" });
            this.state.embeddedTab = { model: false, columns: [], rows: [], total: 0 };
        } finally {
            this.state.rowsLoading = false;
        }
    }

    async openEmbeddedRow(row) {
        const resModel = row.res_model || this.state.embeddedTab.model;
        const resId = row.res_id || row.id;
        if (!resModel || !resId) return;
        await this.action.doAction(
            {
                type: "ir.actions.act_window",
                res_model: resModel,
                res_id: resId,
                views: [[false, "form"]],
                view_mode: "form",
                target: "new",
            },
            {
                onClose: async () => {
                    await this.loadEmbeddedTab(this.state.activeTabCode);
                },
            }
        );
    }

    async selectTab(tab) {
        this.state.execMode = false;
        this.state.execDrill = false;
        this.state.activeTabCode = tab.code;
        this.state.searchQuery = "";
        if (tab.tab_type === "odoo_action") {
            if (tab.target_ref) {
                await this.action.doAction(tab.target_ref);
            } else if (tab.code === "my_todo" || tab.code === "patients") {
                await this.loadEmbeddedTab(tab.code);
            }
        }
    }

    async selectTile(tileId, offset = 0) {
        this.state.activeTileId = tileId;
        this.state.offset = offset;
        this.state.rowsLoading = true;
        try {
            const cid = this.state.selectedClinicId ? parseInt(this.state.selectedClinicId, 10) : false;
            const pid = this.state.previewNodeId ? parseInt(this.state.previewNodeId, 10) : false;
            const ps = this.state.patientStatusFilter || "active";
            const res = await this.orm.call("workspace.tile", "get_tile_rows", [
                tileId,
                this.state.departmentCode || false,
                this.state.pageSize,
                offset,
                cid,
                pid,
                ps,
            ]);
            this.state.table = res;
        } catch (e) {
            this.notification.add(e.message || "Failed to load tile rows.", { type: "danger" });
            this.state.table = { columns: [], rows: [], total: 0 };
        } finally {
            this.state.rowsLoading = false;
        }
    }

    async onRowClick(row) {
        const tile = this.activeTile;
        if (!tile || !tile.has_row_action || !row.id) {
            return;
        }
        try {
            const act = await this.orm.call("workspace.tile", "open_tile_row_action", [
                tile.id,
                row.id,
            ]);
            if (act) {
                if (act.type === "ir.actions.act_window" && !act.views) {
                    const modes = (act.view_mode || "form").split(",").map((m) => m.trim()).filter(Boolean);
                    act.views = modes.map((m) => [false, m === "tree" ? "list" : m]);
                }
                await this.action.doAction(act, {
                    onClose: async () => {
                        await this.loadBootstrap(this.state.departmentCode);
                    },
                });
            }
        } catch (e) {
            this.notification.add(e.message || "Could not open record action.", { type: "danger" });
        }
    }

    async prevPage() {
        const nextOffset = Math.max(0, this.state.offset - this.state.pageSize);
        if (nextOffset !== this.state.offset && this.state.activeTileId) {
            await this.selectTile(this.state.activeTileId, nextOffset);
        }
    }

    async nextPage() {
        const nextOffset = this.state.offset + this.state.pageSize;
        if (nextOffset < this.state.table.total && this.state.activeTileId) {
            await this.selectTile(this.state.activeTileId, nextOffset);
        }
    }

    async refreshAll() {
        await this.loadBootstrap(this.state.departmentCode);
    }

    async syncMetabaseNow() {
        this.state.syncing = true;
        try {
            await this.orm.call("workspace.metabase.card", "cron_sync_all_cards", []);
            await this.loadBootstrap(this.state.departmentCode);
            this.notification.add("Metabase cards synced.", { type: "success" });
        } catch (e) {
            this.notification.add(e.message || "Metabase sync failed.", { type: "danger" });
        } finally {
            this.state.syncing = false;
        }
    }

    openTileSetup() {
        this.action.doAction("my_workspace.action_workspace_tiles");
    }

    openHierarchySetup() {
        this.action.doAction("my_workspace.action_workspace_org_nodes");
    }
}

MyWorkspaceDashboard.template = "my_workspace.DashboardTemplate";
registry.category("actions").add("my_workspace.dashboard_action", MyWorkspaceDashboard);
