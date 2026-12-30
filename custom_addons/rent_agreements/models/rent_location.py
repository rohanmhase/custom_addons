# -*- coding: utf-8 -*-
import logging

from odoo import api, fields, models

_logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# FETCH SOURCES — the only place that knows where locations come from.
#
# Locations are fetched ONE-WAY from these models into the read-only
# rent.location list; nothing is ever created or updated back on them.
# If your clinic master uses a different technical model/field, edit this
# list only — e.g. ("clinic.branch", "clinic").
# ---------------------------------------------------------------------------
LOCATION_SOURCES = [
    ("clinic.clinic", "clinic"),       # clinic master (auto-detected if installed)
    ("stock.warehouse", "warehouse"),  # Odoo Inventory warehouses
]


class RentLocation(models.Model):
    """Location list, auto-fetched from the source masters.

    This model is a one-way mirror: `_sync_from_sources` copies the name of
    every record of LOCATION_SOURCES here (creating / refreshing / archiving
    rows), and NOTHING is ever written back to the source models. Manual rows
    are allowed but harmless — they never propagate anywhere.
    """

    _name = "rent.location"
    _inherit = ["rent.soft.delete.mixin"]
    _description = "Location"
    _order = "name"

    name = fields.Char(string="Location", required=True, index=True)
    source = fields.Selection(
        selection=[
            ("clinic", "Clinic"),
            ("warehouse", "Warehouse"),
            ("manual", "Manual"),
        ],
        string="Fetched From",
        default="manual",
        readonly=True,
    )
    source_model = fields.Char(
        string="Source Model", readonly=True, index=True,
        help="Technical model of the source record, e.g. clinic.clinic.",
    )
    source_id = fields.Integer(
        string="Source Record ID", readonly=True,
        help="ID of the source record this location was fetched from.",
    )
    source_label = fields.Char(string="Source Record", compute="_compute_source_label")
    property_type = fields.Selection(
        [("clinic", "Clinic"), ("office", "Office"), ("warehouse", "Warehouse")],
        string="Property Type", default="clinic")
    active = fields.Boolean(default=True)

    currency_id = fields.Many2one(
        "res.currency", default=lambda self: self.env.company.currency_id
    )
    agreement_ids = fields.One2many("rent.agreement", "location_id", string="Rent Agreements")
    license_ids = fields.One2many("rent.license", "location_id", string="Licences")

    agreement_count = fields.Integer(compute="_compute_counts")
    license_count = fields.Integer(compute="_compute_counts")
    current_monthly_rent = fields.Monetary(
        string="Current Monthly Rent", compute="_compute_counts",
        currency_field="currency_id",
    )

    _sql_constraints = [
        (
            "source_uniq",
            "unique(source_model, source_id)",
            "This location is already linked to that source record.",
        ),
    ]

    def _compute_source_label(self):
        for rec in self:
            rec.source_label = (
                "%s,%s" % (rec.source_model, rec.source_id)
                if rec.source_model and rec.source_id
                else "—"
            )

    @api.depends(
        "agreement_ids", "agreement_ids.state",
        "agreement_ids.period_ids.monthly_rent",
        "agreement_ids.period_ids.date_from", "agreement_ids.period_ids.date_to",
        "license_ids",
    )
    def _compute_counts(self):
        for rec in self:
            running = rec.agreement_ids.filtered(lambda a: a.state == "running")
            rec.agreement_count = len(rec.agreement_ids)
            rec.license_count = len(rec.license_ids)
            rec.current_monthly_rent = sum(a.period_amount_total for a in running)

    # -----------------------------------------------------------------
    # one-way fetch engine
    # -----------------------------------------------------------------
    @api.model
    def _sync_from_sources(self):
        """Fetch/refresh the location list from LOCATION_SOURCES.

        Strictly one-way: this method only READS the source models.
        - new source record      -> new row here
        - renamed source record  -> name refreshed here
        - archived source record -> row archived here
        - deleted source record  -> row archived here (history on old
          agreements/licences is preserved)

        A source that is missing or broken (e.g. its database table is out of
        sync with its code) is SKIPPED with a log warning — fetching can never
        crash an install, a form or the cron.
        """
        # NOTE: active_test=False so that already-archived mirror rows are found
        # and updated (or re-activated) instead of being re-created.
        Location = self.sudo().with_context(active_test=False)
        for model_name, label in LOCATION_SOURCES:
            if model_name not in self.env:
                _logger.debug(
                    "rent.location fetch: %s is not installed, skipping.", model_name
                )
                continue
            try:
                with self.env.cr.savepoint():
                    self._sync_source_model(Location, model_name, label)
            except Exception:
                _logger.exception(
                    "rent.location fetch: source %s could not be read and was "
                    "skipped this run (its locations are not refreshed).",
                    model_name,
                )
        return True

    @api.model
    def _sync_source_model(self, Location, model_name, label):
        Source = self.env[model_name].sudo().with_context(active_test=False)
        seen_ids = []
        failures = 0
        for src in Source.search([]):
            seen_ids.append(src.id)
            try:
                name = src.display_name or str(src.id)
                active_val = bool(src.active) if "active" in src._fields else True
            except Exception:
                failures += 1
                continue
            loc = Location.search(
                [("source_model", "=", model_name), ("source_id", "=", src.id)],
                limit=1,
            )
            if loc:
                if loc.name != name or loc.active != active_val:
                    loc.write({"name": name, "active": active_val})
            else:
                Location.create({
                    "name": name,
                    "source": label,
                    "source_model": model_name,
                    "source_id": src.id,
                    "active": active_val,
                })
        if failures:
            _logger.warning(
                "rent.location fetch: %s record(s) of %s could not be read and "
                "were skipped.",
                failures, model_name,
            )
        # archive mirrors whose source record disappeared
        gone = Location.search([
            ("source_model", "=", model_name),
            ("source_id", "not in", seen_ids or [0]),
        ])
        if gone:
            gone.write({"active": False})

    @api.model
    def _cron_sync_locations(self):
        return self._sync_from_sources()

    def action_fetch_locations(self):
        """Button: refresh the list now."""
        self._sync_from_sources()
        installed = [m for m, _ in LOCATION_SOURCES if m in self.env]
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Locations refreshed",
                "message": "Fetched from: %s" % (", ".join(installed) or "no source installed"),
                "type": "success",
                "sticky": False,
            },
        }

    # -----------------------------------------------------------------
    # smart buttons
    # -----------------------------------------------------------------
    def action_open_agreements(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": "Rent Agreements",
            "res_model": "rent.agreement",
            "view_mode": "tree,form",
            "domain": [("location_id", "=", self.id)],
            "context": {"default_location_id": self.id},
        }

    def action_open_licenses(self):
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": "Licences",
            "res_model": "rent.license",
            "view_mode": "tree,form",
            "domain": [("location_id", "=", self.id)],
            "context": {"default_location_id": self.id},
        }
