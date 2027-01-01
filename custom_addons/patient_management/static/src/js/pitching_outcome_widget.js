/** @odoo-module **/

import { Component, xml } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { standardFieldProps } from "@web/views/fields/standard_field_props";

class PitchingOutcomeWidget extends Component {
    static props = { ...standardFieldProps };

    static template = xml`
        <div class="d-flex align-items-center gap-3">
            <t t-foreach="visibleOptions" t-as="option" t-key="option.value">
                <button type="button"
                        t-att-title="option.label"
                        t-att-aria-label="option.label"
                        t-att-aria-pressed="value === option.value"
                        t-att-disabled="props.readonly"
                        t-on-click="() => this.selectOutcome(option.value)"
                        t-att-style="getStyle(option)">
                    <i t-if="!props.readonly &amp;&amp; value === option.value" 
                       class="fa fa-check"
                       style="color: white; font-size: 15px;"/>
                </button>
            </t>
        </div>
    `;

    get options() {
        return [
            { value: "positive", label: "Green", color: "#22C55E" },
            { value: "neutral", label: "Amber", color: "#F59E0B" },
            { value: "negative", label: "Red", color: "#EF4444" },
        ];
    }

    get visibleOptions() {
    if (this.props.readonly) {
        return this.options.filter(
            option => option.value === this.value
        );
    }

    return this.options;
}

    get value() {
        return this.props.record.data[this.props.name];
    }

    getStyle(option) {
        const selected = !this.props.readonly &&
                 this.value === option.value;

        return `
            width: 24px;
            height: 24px;
            border-radius: 50%;
            background-color: ${option.color};
            border: 2px solid white;
            cursor: ${this.props.readonly ? "default" : "pointer"};
            box-shadow: ${selected
                ? "0 0 0 2px " + option.color
                : "none"};
            display: inline-flex;
            align-items: center;
            justify-content: center;
        `;
    }

    async selectOutcome(value) {
        if (!this.props.readonly) {
            await this.props.record.update({
                [this.props.name]: value,
            });
        }
    }
}

registry.category("fields").add("pitching_outcome_circle", {
    component: PitchingOutcomeWidget,
    supportedTypes: ["selection"],
});