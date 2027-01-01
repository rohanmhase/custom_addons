/** @odoo-module **/

import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { listView } from "@web/views/list/list_view";
import { ListRenderer } from "@web/views/list/list_renderer";

class ExtensionPitchingListRenderer extends ListRenderer {
    setup() {
        super.setup();
        this.pitchingOrm = useService("orm");
        this.pitchingAction = useService("action");
        this.openingPitching = false;
    }

    async onCellClicked(record, column, ev) {
        if (record.resModel !== "clinic.patient" || !record.resId) {
            return super.onCellClicked(record, column, ev);
        }

        ev.preventDefault();
        ev.stopPropagation();

        if (this.openingPitching) {
            return;
        }

        this.openingPitching = true;
        try {
            const action = await this.pitchingOrm.call(
                "clinic.patient",
                "action_open_pitching",
                [[record.resId]]
            );
            await this.pitchingAction.doAction({
                ...action,
                views: action.views || [[false, "form"]],
            });
        } finally {
            this.openingPitching = false;
        }
    }
}

registry.category("views").add("extension_pitching_list", {
    ...listView,
    Renderer: ExtensionPitchingListRenderer,
});
