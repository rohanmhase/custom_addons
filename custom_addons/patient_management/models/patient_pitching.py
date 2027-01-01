from odoo import models, fields
from odoo.exceptions import ValidationError, UserError

class PatientPitching(models.Model):
    _name = 'patient.pitching'
    _description = 'Patient Pitching'
    _order = 'id desc'

    patient_id = fields.Many2one(
        'clinic.patient',
        string='Patient',
        required=True,
        ondelete='cascade',
        index=True,
    )

    pitching_type = fields.Selection(
        [
            ('hard', 'Hard Pitch'),
            ('soft', 'Soft Pitch'),
        ],
        string='Pitching Type',
        required=True,
    )

    remarks = fields.Text(
        string='Pitch', required=True,)

    patient_remarks = fields.Text(
        string='Patient Remark',
    )

    pitching_outcome = fields.Selection([
        ('positive', 'Green'),
        ('neutral', 'Amber'),
        ('negative', 'Red'),], string='Pitching Outcome', required=True)

    def _default_department_code(self):
        ctx_code = self.env.context.get('default_department_code')
        if ctx_code in ('RS', 'CS', 'BM'):
            return ctx_code
        if 'workspace.org.node' in self.env:
            node = self.env['workspace.org.node'].sudo().search(
                [('user_id', '=', self.env.uid), ('active', '=', True)], limit=1
            )
            if node and node.department_id and node.department_id.code in ('RS', 'CS', 'BM'):
                return node.department_id.code
        return False

    department_code = fields.Selection(
        [
            ('RS', 'RS'),
            ('CS', 'CS'),
            ('BM', 'BM'),
        ],
        string='Department',
        index=True,
        default=_default_department_code,
    )

    pitching_history_ids = fields.One2many(
        related='patient_id.pitching_ids',
        string='Pitching History',
        readonly=True,
    )

    def action_archive(self):
        # 1. Check if the action was triggered from our locked-down dashboard
        if self.env.context.get('block_archive'):
            raise UserError("You cannot archive records directly from the Dashboard view.")

        # 2. Otherwise, allow normal archiving behavior
        return super().action_archive()