# -*- coding: utf-8 -*-
from odoo import api, fields, models
from odoo.exceptions import ValidationError


class RentLicenseRenewWizard(models.TransientModel):
    _name = "rent.license.renew.wizard"
    _description = "Renew Licence"

    license_id = fields.Many2one("rent.license", required=True, ondelete="cascade")
    license_name = fields.Char(related="license_id.name", string="Licence Name (read-only)")
    location_id = fields.Many2one(related="license_id.location_id")
    old_date_start = fields.Date(related="license_id.date_start")
    old_date_end = fields.Date(related="license_id.date_end")

    new_date_start = fields.Date(string="New Start Date", required=True)
    new_date_end = fields.Date(string="New End Date", required=True)

    @api.model
    def default_get(self, fields_list):
        res = super().default_get(fields_list)
        if res.get("license_id"):
            lic = self.env["rent.license"].browse(res["license_id"]).exists()
            if lic and lic.date_end and "new_date_start" in fields_list:
                res.setdefault("new_date_start", lic.date_end)
        return res

    def action_renew(self):
        self.ensure_one()
        lic = self.license_id
        if self.new_date_end < self.new_date_start:
            raise ValidationError("New end date cannot be before the new start date.")

        new_license = self.env["rent.license"].create(
            {
                "name": lic.name,
                "license_number": lic.license_number,
                "issuing_authority": lic.issuing_authority,
                "location_id": lic.location_id.id,
                "date_start": self.new_date_start,
                "date_end": self.new_date_end,
                "currency_id": lic.currency_id.id,
                "company_id": lic.company_id.id,
                "reminder_thresholds": lic.reminder_thresholds,
                "recipient_mode": lic.recipient_mode,
                "recipient_ids": [(6, 0, lic.recipient_ids.ids)],
                "note": "Renewal of %s." % lic.display_name,
            }
        )
        lic.message_post(body="Renewal draft created: %s." % new_license.display_name)
        return {
            "type": "ir.actions.act_window",
            "name": "Renewed Licence",
            "res_model": "rent.license",
            "res_id": new_license.id,
            "view_mode": "form",
        }
