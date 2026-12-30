# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class RentConfig(models.Model):
    """Single configuration record for Rent & Agreements.

    There is no settings screen: every global value the app needs (reminder
    days, recipient mode, the global mail-person list) lives here, under
    Configuration > Reminder Configuration, and the app only ever fetches
    from this record (`_get_config`).
    """

    _name = "rent.config"
    _description = "Rent & Agreements Configuration"
    _rec_name = "name"

    name = fields.Char(
        string="Title", required=True, default="Reminder Configuration", readonly=True,
    )
    default_reminder_thresholds = fields.Char(
        string="Default Reminder Days Before",
        default="30,15,7,1",
        help="Comma-separated days before the end date, e.g. 30,15,7,1. "
        "Used as the default on new rent agreements and licences.",
    )
    default_recipient_mode = fields.Selection(
        selection=[
            ("global", "Global list only"),
            ("specific", "Specific people"),
            ("both", "Global list + specific people"),
        ],
        string="Default Recipient Mode",
        default="global",
        required=True,
        help="How recipients are chosen on new records.",
    )
    default_recipient_ids = fields.Many2many(
        "res.partner",
        string="Global Reminder Recipients",
        help="People who receive expiry reminders when a record uses "
        "'Global list only' or 'Global list + specific people' ('all' list).",
    )

    @api.model
    def _get_config(self):
        """Single fetch point used by the whole app (creates the record if missing)."""
        config = self.sudo().search([], limit=1)
        if not config:
            config = self.sudo().create({})
        return config

    @api.constrains("default_reminder_thresholds")
    def _check_default_reminder_thresholds(self):
        parser = self.env["rent.reminder.mixin"]._parse_thresholds
        for rec in self:
            try:
                parser(rec.default_reminder_thresholds)
            except ValidationError as err:
                raise ValidationError(str(err))
