from odoo import models, fields, api
from datetime import datetime, timedelta
from odoo.exceptions import ValidationError, UserError


class CaseTaking(models.Model):
    _name = "patient.case_taking"
    _description = "Case Taking"

    patient_id = fields.Many2one("clinic.patient", string="Patient", required=True, readonly=True)
    doctor_id = fields.Many2one("res.users", string="Doctor", required=True, default=lambda self: self.env.user, readonly=True)
    case_taking_date = fields.Date(string="Case Taking Date", required=True, default=lambda self: self._ist_date(), readonly=True)
    k_c_o = fields.Char(string="K/C/O", required=True) # Known case of
    p_h_o = fields.Char(string="P/H/O", required=True) # Past history of
    s_h = fields.Char(string="Sx/H", required=True) # Surgical history
    f_h = fields.Char(string="F/H", required=True) # Family history
    allergies = fields.Char(string="Allergies", required=True)
    c_o = fields.Char(string="C/O", required=True)
    medications = fields.Char(string="Medications", required=True)

    habits = fields.Char(string="Habits", required=True)
    mal = fields.Char(string="Mal", required=True)
    mutra = fields.Char(string="Mutra", required=True)
    nakta = fields.Char(string="Nakta", required=True)
    kshudha = fields.Char(string="Kshudha", required=True)
    nidra = fields.Char(string="Nidra", required=True)
    jivha = fields.Char(string="Jivha", required=True)
    crepts_rt = fields.Char(string="Crepts Right", required=True)
    crepts_lt = fields.Char(string="Crepts Left", required=True)
    shin_tenderness_rt = fields.Char(string="Shin Tenderness Right", required=True)
    shin_tenderness_lt = fields.Char(string="Shin Tenderness Left", required=True)
    swelling_rt = fields.Char(string="Swelling Right", required=True)
    swelling_lt = fields.Char(string="Swelling Left", required=True)
    rom_rt = fields.Char(string="ROM Right", required=True)
    rom_lt = fields.Char(string="ROM Left", required=True)
    slr_rt = fields.Char(string="SLR Right", required=True)
    slr_lt = fields.Char(string="SLR Left", required=True)
    pedal_oedema_rt = fields.Char(string="Pedal Oedema Right", required=True)
    pedal_oedema_lt = fields.Char(string="Pedal Oedema Left", required=True)
    pain_rt = fields.Char(string="Pain Right", required=True)
    pain_lt = fields.Char(string="Pain Left", required=True)
    deformity_rt = fields.Char(string="Deformity Right", required=True)
    deformity_lt = fields.Char(string="Deformity Left", required=True)
    diet = fields.Char(string="Diet", required=True)
    diagnosis = fields.Char(string="Diagnosis", required=True)
    adv_investigation = fields.Char(string="Adv Investigation", required=True)
    adv_treatment = fields.Char(string="Adv Treatment", required=True)
    MILESTONE_SELECTION = [
        ('1_5', '1-5'),
        ('5_10', '5-10'),
        ('10_15', '10-15'),
        ('15_20', '15-20'),
        ('20_25', '20-25'),
        ('25_30', '25-30'),
        ('30_35', '30-35'),
        ('35_40', '35-40'),
        ('40_45', '40-45'),
        ('45_50', '45-50'),
        ('50_55', '50-55'),
        ('55_60', '55-60'),
        ('60_65', '60-65'),
        ('65_70', '65-70'),
        ('70_75', '70-75'),
        ('75_80', '75-80'),
        ('80_plus', '80+'),
    ]
    adv_rx = fields.Char(string="Advise Rx")
    treatment = fields.Char(string="Treatment")
    notes = fields.Char(string="Notes")
    active = fields.Boolean(default=True)

    XRAY_CHANGE_SELECTION = [
        ('20_therapies', 'Change Promised After 20 Therapies'),
        ('40_therapies', 'Change Promised After 40 Therapies'),
        ('60_therapies', 'Change Promised After 60 Therapies'),
        ('80_therapies', 'Change Promised After 80 Therapies'),
    ]

    assurance_milestone = fields.Selection(MILESTONE_SELECTION, string="Days")
    assurance_guess_state = fields.Selection([
        ('improvement', 'Improvement'),
    ], string="Guess State")

    # Numeric improvement percentages & X-Ray milestone promised to patient
    swelling_improvement_pct = fields.Integer(string="Swelling Improvement (%)")
    pain_relief_improvement_pct = fields.Integer(string="Pain Relief Improvement (%)")
    stiffness_improvement_pct = fields.Integer(string="Stiffness Improvement (%)")
    xray_change_milestone = fields.Selection([("yes", "Yes"), ("no", "No")], string="X-Ray Changes")

    # Preserved legacy boolean columns (auto-synced for backward compatibility)
    outcome_swelling = fields.Boolean(string="Swelling")
    outcome_pain_relief = fields.Boolean(string="Pain Relief")
    outcome_stiffness = fields.Boolean(string="Stiffness")
    outcome_xray_changes = fields.Boolean(string="X-Ray Changes")

    @api.constrains(
        'assurance_milestone',
        'swelling_improvement_pct',
        'pain_relief_improvement_pct',
        'stiffness_improvement_pct',
        'xray_change_milestone',
    )
    def _check_mandatory_assurance(self):
        for rec in self:
            if not rec.assurance_milestone:
                raise ValidationError("Assurance: Please select a Milestone before saving.")
            for label, val in (
                ("Swelling", rec.swelling_improvement_pct),
                ("Pain Relief", rec.pain_relief_improvement_pct),
                ("Stiffness", rec.stiffness_improvement_pct),
            ):
                if val is None or val < 0 or val > 100:
                    raise ValidationError(f"Assurance: {label} improvement percentage must be between 0 and 100.")
            if not any([
                (rec.swelling_improvement_pct or 0) > 0,
                (rec.pain_relief_improvement_pct or 0) > 0,
                (rec.stiffness_improvement_pct or 0) > 0,
            ]):
                raise ValidationError(
                    "Assurance: Enter a promised improvement percentage (> 0%) for at least one of Swelling, Pain Relief, or Stiffness."
                )
            if not rec.xray_change_milestone:
                raise ValidationError("Assurance: Please select the X-Ray Changes milestone.")

    @api.onchange(
        'assurance_milestone',
        'swelling_improvement_pct',
        'pain_relief_improvement_pct',
        'stiffness_improvement_pct',
        'xray_change_milestone',
    )
    def _onchange_assurance_fields(self):
        for rec in self:
            if not rec.assurance_milestone:
                rec.swelling_improvement_pct = 0
                rec.pain_relief_improvement_pct = 0
                rec.stiffness_improvement_pct = 0
                rec.xray_change_milestone = False
            rec.outcome_swelling = bool((rec.swelling_improvement_pct or 0) > 0)
            rec.outcome_pain_relief = bool((rec.pain_relief_improvement_pct or 0) > 0)
            rec.outcome_stiffness = bool((rec.stiffness_improvement_pct or 0) > 0)
            rec.outcome_xray_changes = bool(rec.xray_change_milestone)

    def _ist_date(self):

        utc = (datetime.now())
        td = timedelta(hours=5, minutes=30)
        ist_date = utc + td
        return ist_date.date()

    def unlink(self):
        for record in self:
            record.active = False
        # Do not call super() → prevents actual deletion
        return True

    def action_archive(self):
        # 1. Check if the action was triggered from our locked-down dashboard
        if self.env.context.get('block_archive'):
            raise UserError("You cannot archive records directly from the Dashboard view.")