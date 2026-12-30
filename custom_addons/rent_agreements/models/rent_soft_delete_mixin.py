# -*- coding: utf-8 -*-
from odoo import api, fields, models, _
from odoo.exceptions import AccessError

ADMIN_GROUP = "rent_agreements.group_rent_agreements_manager"


class RentSoftDeleteMixin(models.AbstractModel):
    """Three-stage life cycle, nothing is ever physically deleted:
        1. active    -> visible everywhere
        2. archived   -> active=False, can be unarchived
        3. deleted    -> deleted=True, hidden even from the Archived filter
    """

    _name = "rent.soft.delete.mixin"
    _description = "Soft Delete (active / archived / deleted)"

    active = fields.Boolean(default=True, index=True)
    deleted = fields.Boolean(string="Deleted", default=False, readonly=True,
                             copy=False, index=True)
    deleted_at = fields.Datetime(string="Deleted On", readonly=True, copy=False)
    deleted_by = fields.Many2one("res.users", string="Deleted By", readonly=True, copy=False)

    # ---- helpers ------------------------------------------------------
    def _emi_check_admin(self):
        if not (self.env.su or self.env.user.has_group(ADMIN_GROUP)):
            raise AccessError(_("Only an Administrator can archive or delete records."))

    def _emi_write(self, vals):
        """Write the flags directly: never staged by the approval mixin, never
        blocked by record rules, never touching the business fields."""
        return self.with_context(active_test=False,
                                 rent_approval_skip=True).sudo().write(vals)

    # ---- stage 1 -> 2 -------------------------------------------------
    def action_soft_delete(self):
        self._emi_check_admin()
        self.filtered(lambda r: not r.deleted)._emi_write({"active": False})
        return True

    # ---- stage 2 -> 1 -------------------------------------------------
    def action_unarchive(self):
        self._emi_check_admin()
        for rec in self:
            if rec.deleted:
                raise AccessError(_("This record is deleted and cannot be brought back."))
        self._emi_write({"active": True})
        return True

    # ---- stage 2 -> 3 -------------------------------------------------
    def action_delete_forever(self):
        self._emi_check_admin()
        self.filtered(lambda r: not r.deleted)._emi_write({
            "active": False,
            "deleted": True,
            "deleted_at": fields.Datetime.now(),
            "deleted_by": self.env.uid,
        })
        return True

    # ---- the Delete button does everything ----------------------------
    def unlink(self):
        """Active -> archived. Archived -> deleted. Deleted -> nothing.
        Never raises a foreign-key error, never loses data."""
        self._emi_check_admin()
        live = self.filtered(lambda r: not r.deleted)
        live.filtered(lambda r: r.active)._emi_write({"active": False})
        live.filtered(lambda r: not r.active)._emi_write({
            "active": False,
            "deleted": True,
            "deleted_at": fields.Datetime.now(),
            "deleted_by": self.env.uid,
        })
        return True