# -*- coding: utf-8 -*-
"""The state machine: every button a user can press lives here."""
import logging
from datetime import timedelta

from odoo import api, fields, models, _
from odoo.exceptions import UserError

from .sla_math import add_working_seconds
from .svcticket_sla import team_window, _now_ist, _to_utc

_logger = logging.getLogger(__name__)

RESOLVED_AUTO_CLOSE_DAYS = 7  # overridable via settings


class SvcTicketFlow(models.Model):
    _inherit = "svcticket.ticket"

    # ============================================================ facility
    def _broadcast(self):
        """Tell the team a new ticket needs an owner."""
        for ticket in self:
            team = ticket.team_id
            if not team or team.assignment_mode != "broadcast" or not team.member_ids:
                continue
            self.env["svcticket.channel"].notify(
                ticket, team.member_ids.mapped("partner_id"),
                _("New ticket: %s") % ticket.name,
                _("<b>%s</b> at %s needs an owner. First to accept gets it.")
                % (ticket.name, ticket.location_id.name))

    @api.model
    def cron_broadcast_timeout(self):
        """Nobody accepted a broadcast ticket in time -> pin it on the team leads.

        Runs every 30 minutes. Only touches tickets that are still unclaimed on a
        broadcast team and are older than that team's broadcast timeout.
        """
        now = fields.Datetime.now()
        tickets = self.search([
            ("state", "in", ("new", "acknowledged")),
            ("assignee_ids", "=", False),
            ("team_id", "!=", False),
        ])
        for ticket in tickets:
            team = ticket.team_id
            if team.assignment_mode != "broadcast" or not team.lead_ids:
                continue
            timeout = team.broadcast_timeout or 4.0
            if (now - ticket.create_date).total_seconds() < timeout * 3600:
                continue
            ticket.write({"assignee_ids": [(6, 0, team.lead_ids.ids)]})
            ticket.message_post(body=_(
                "Nobody picked this up within %s hours, so it was assigned to the "
                "team lead automatically.") % timeout)
            ticket._mail_lead(
                _("Unclaimed ticket: %s") % ticket.name,
                _("<b>%s</b> at %s sat unclaimed for %s hours. It is assigned to you now.")
                % (ticket.name, ticket.location_id.name, timeout),
                [(_("Ticket"), ticket.name),
                 (_("Location"), ticket.location_id.name),
                 (_("Unclaimed for"), "%s hours" % timeout)])
            ticket._log_event("assigned", note=_("Broadcast timeout - assigned to team lead"))
        return True

    # ========================================================= communication
    def action_send_update(self):
        """Post an update: logged in the Communications tab AND mailed to
        the reporter + assignees through chatter."""
        self.ensure_one()
        body = (self.draft_message or "").strip()
        if not body or body == "<p></p>":
            raise UserError(_("You cannot send an empty update."))

        self.env["svcticket.conversation.log"].create({
            "ticket_id": self.id, "author_id": self.env.user.id,
            "message": body, "is_internal": False,
        })
        recipients = (
                self.reporter_id.partner_id
                | self.assignee_ids.mapped("partner_id")
        ).filtered(lambda partner: partner.email)
        recipients -= self.env.user.partner_id
        subject = _("Update on %s - %s") % (self.name, self.location_id.name)

        self.sudo().with_context(mail_notify_force_send=True).message_post(
            body=body,
            subject=subject,
            partner_ids=recipients.ids,
            subtype_xmlid="mail.mt_comment",
            message_type="comment",
        )
        self.draft_message = False
        return True

    def action_save_internal_note(self):
        """Internal note: logged in the Communications tab, never mailed."""
        self.ensure_one()
        body = (self.draft_message or "").strip()
        if not body or body == "<p></p>":
            raise UserError(_("You cannot save an empty internal note."))

        self.env["svcticket.conversation.log"].create({
            "ticket_id": self.id, "author_id": self.env.user.id,
            "message": body, "is_internal": True,
        })
        self.message_post(body=body, subtype_xmlid="mail.mt_note")
        self.draft_message = False
        return True

    # ======================================================= genuine check
    def _approval_approvers(self):
        """Sub-category approvers first, then the main category's."""
        self.ensure_one()
        cat = self._config_category()
        return cat.approver_ids or self.category_id.approver_ids

    def _can_approve_ticket(self):
        self.ensure_one()
        return self.env.user in self.current_approver_ids.mapped("user_id")

    def action_approve_ticket(self):
        for ticket in self:
            if ticket.state != "pending_approval":
                raise UserError(_("This ticket is not waiting for approval."))
            if not ticket._can_approve_ticket():
                raise UserError(_("Only this category's approvers can approve it."))
            ticket = ticket.sudo()   # the approver need not be in the ticket's team
            # the genuine check is over: the ticket goes back to its team
            ticket.write({"current_owner_type": "team",
                          "current_approver_ids": [(5, 0, 0)]})
            ticket._set_state("new", note=_("Approved as genuine"))
            ticket.message_post(body=_("Ticket approved by %s. Work can start.")
                                % self.env.user.name)
        return True

    def action_reject_ticket(self):
        self.ensure_one()
        if self.state != "pending_approval":
            raise UserError(_("This ticket is not waiting for approval."))
        if not self._can_approve_ticket():
            raise UserError(_("Only this category's approvers can reject it."))
        return {
            "type": "ir.actions.act_window",
            "name": _("Reject Ticket"),
            "res_model": "svcticket.reject.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_ticket_id": self.id},
        }

    def action_do_reject_ticket(self, reason):
        """Called by the rejection wizard - the reason is kept for the reporter."""
        for ticket in self:
            if ticket.state != "pending_approval":
                raise UserError(_("This ticket is not waiting for approval."))
            if not ticket._can_approve_ticket():
                raise UserError(_("Only this category's approvers can reject it."))
            ticket = ticket.sudo()
            ticket.write({"current_approver_ids": [(5, 0, 0)],
                          "current_owner_type": "team",
                          "current_team_id": ticket.team_id.id or False,
                          "current_user_id": False})
            ticket._open_lines().action_close("rejected")
            ticket._set_state("rejected", note=_("Rejected at intake"))
            ticket.message_post(body=_("Ticket rejected by %s.<br/>Reason: %s")
                                % (self.env.user.name, reason))
            ticket._log_event("rejected", note=reason)
            ticket._mail_intake_rejected(reason)
        return True

    def action_send_po(self):
        """PO team: fill the PO and mail it to the approvers with the PDF attached."""
        self.ensure_one()
        return self._wizard("svcticket.po.wizard", _("Send PO for Approval"),
                            {"ticket_id": self.id})
    def action_send_approved_pos_to_accounts(self):
        """PO Team explicitly finishes the PO batch and sends approved POs
        to Accounts.
        """
        self.ensure_one()

        if self.state != "po_pending":
            raise UserError(_("This ticket is not in the PO stage."))
        if (self.current_owner_type != "team"
                or not self.current_team_id
                or self.current_team_id.team_type != "po_team"
                or not self.can_act):
            raise UserError(_("Only the PO Team holding this ticket can send it to Accounts."))

        unfinished = self.po_ids.filtered(
            lambda po: po.state in ("draft", "pending"))
        if unfinished:
            raise UserError(_(
                "Some POs are still drafts or awaiting approval. Finish those decisions "
                "before sending the approved POs to Accounts."))

        approved = self.po_ids.filtered(lambda po: po.state == "approved")
        if not approved:
            raise UserError(_("There are no approved POs to forward."))

        if self.hold_urgent_order:
            home_team = self.team_id
            if not home_team:
                raise UserError(_("This urgent PO ticket has no Home Team to return to."))

            fix_stage = self._fix_stage()
            open_lines = self._open_lines()
            home_fix_lines = open_lines.filtered(
                lambda line: line.clock_team_id == home_team
                             and line.stage_id == fix_stage
                             and not line.is_vetting
            )

            # Resume the Home Team's paused Fix clock; close PO/approval clocks.
            for line in open_lines:
                if line in home_fix_lines:
                    if line.state == "paused":
                        line.action_resume(_("Urgent approved PO returned to Home Team"))
                else:
                    line.action_close("handoff")

            self.sudo().write({
                "current_owner_type": "team",
                "current_approver_ids": [(5, 0, 0)],
                "current_team_id": home_team.id,
                "current_user_id": False,
            })

            # If no Home Team Fix clock was open, start one.
            if not home_fix_lines:
                self.env["svcticket.sla.line"].sudo().open_for(
                    self, "facility", stage=fix_stage)

            self._set_state(
                "in_progress",
                note=_("Urgent approved PO batch returned to Home Team"))
            self._log_event(
                "handoff",
                from_lane="po",
                to_lane="facility",
                note=_("Urgent approved POs returned to Home Team: %s")
                     % ", ".join(approved.mapped("name")))
            self.message_post(body=_(
                "The PO Team forwarded the approved urgent PO batch to the Home Team."))

            self._mail_urgent_pos_returned(approved)
            return True

        team = self.env["svcticket.team"].search(
            [("team_type", "=", "account_team"), ("active", "=", True)], limit=1)
        if not team:
            raise UserError(_(
                "No active accounts team is configured. Configuration > Teams."))

        # Preserve Bug 6: pause—not reset—the dynamically assigned Home Team's
        # Fix budget, and close the other team's open task clocks.
        fix_stage = self._fix_stage()
        for line in self._open_lines():
            if (line.clock_team_id == self.team_id
                    and line.stage_id == fix_stage):
                if line.state in ("running", "breached"):
                    line.action_pause(_("Home Team Fix time preserved during PO approval"))
            else:
                line.action_close("handoff")

        self.sudo().write({
            "current_owner_type": "team",
            "current_approver_ids": [(5, 0, 0)],
            "current_team_id": team.id,
            "current_user_id": False,
        })

        # A batch uses the standard Director Approved -> Accounts routing
        # rule for its Accounts Fix budget.
        account_rule = self.env["svcticket.handoff"]._by_code("director_approve")
        self.env["svcticket.sla.line"].sudo().open_for(
            self, "payment", stage=fix_stage,
            seconds=account_rule._seconds(self))

        self._set_state("payment_pending", note=_("Approved PO batch sent to Accounts"))
        self._log_event(
            "handoff", from_lane="approver", to_lane="payment",
            note=_("Approved POs sent to Accounts: %s") %
                 ", ".join(approved.mapped("name")))
        self.message_post(body=_("The PO Team sent approved POs to Accounts."))

        for po in approved:
            self._mail_to_pay(po)

        return True

    def action_submit_intake(self):
        """Save (already done by the client) and jump to My Tickets."""
        self.ensure_one()
        return self.env["ir.actions.actions"]._for_xml_id(
            "service_ticket.action_svcticket_ticket_my")

    def action_accept(self):
        manager = self.env.user.has_group("service_ticket.group_manager")
        for ticket in self:
            if ticket.state != "new":
                raise UserError(_("Only new tickets can be accepted."))
            if not manager and not ticket.can_act:
                raise UserError(_("You do not hold ticket %s.") % ticket.name)
            ticket.with_context(
                svcticket_skip_assignee_notification=True
            ).write({
                "assignee_ids": [(4, self.env.uid)],
                "acknowledged_at": fields.Datetime.now(),
            })
            ticket._set_state("acknowledged", note=_("Accepted"))
            ticket._advance_to_fix_clock()
        return True

    def action_start_work(self):
        manager = self.env.user.has_group("service_ticket.group_manager")
        for ticket in self:
            if ticket.state not in ("new", "acknowledged"):
                raise UserError(_("Cannot start work on this ticket."))
            if not manager and not ticket.can_act:
                raise UserError(_("You do not hold ticket %s.") % ticket.name)
            vals = {"started_at": ticket.started_at or fields.Datetime.now(),
                    "acknowledged_at": ticket.acknowledged_at or fields.Datetime.now()}
            if self.env.user not in ticket.assignee_ids:
                vals["assignee_ids"] = [(4, self.env.uid)]
            ticket.write(vals)
            ticket._set_state("in_progress", note=_("Work started"))
            # Start Work can be used directly, without pressing Accept first.
            ticket._advance_to_fix_clock()
        return True

    # ================================================================ holds
    def action_request_hold(self):
        self.ensure_one()
        if self.state not in ("acknowledged", "in_progress"):
            raise UserError(_("Hold can only be requested while working on the ticket."))
        return self._wizard("svcticket.hold.wizard", _("Request Hold"),
                            {"ticket_id": self.id, "pre_hold_state": self.state})

    def _can_vet_hold(self):
        self.ensure_one()
        team = self.current_team_id or self.team_id
        return bool(team and self.env.user in team.lead_ids)

    def action_approve_hold(self):
        self.ensure_one()
        if not self._can_vet_hold():
            raise UserError(_("Only the team lead can approve a hold."))
        if self.state != "hold_requested":
            raise UserError(_("This ticket is not awaiting hold approval."))

        needs_po = self.hold_needs_po or self.hold_reason_id.needs_financials
        self._close_vetting_clock("hold approved")
        # hold_started_at only for plain holds - PO holds move to the PO team
        if not needs_po:
            self.write({"hold_started_at": fields.Datetime.now()})
        self._log_event("hold_approved", note=self.hold_reason_id.name)
        self.message_post(body=_("Hold approved by %s.") % self.env.user.name)

        row = self.env["svcticket.handoff"]._by_code(
            "lead_approve_po" if needs_po else "lead_approve_hold")
        row._perform(self, note=self.hold_reason_id.name or "")
        self._mail_hold_approved(needs_po)
        return True

    def action_reject_hold(self):
        self.ensure_one()
        if not self._can_vet_hold():
            raise UserError(_("Only the team lead can reject a hold."))
        if self.state != "hold_requested":
            raise UserError(_("This ticket is not awaiting hold approval."))
        return self._wizard("svcticket.hold.reject.wizard", _("Reject Hold"), {"ticket_id": self.id})

    def action_resume_work(self):
        manager = self.env.user.has_group("service_ticket.group_manager")
        self.ensure_one()
        if self.state != "on_hold":
            raise UserError(_("Only tickets on hold can be resumed."))
        if not manager and not self.can_act:
            raise UserError(_("You do not hold ticket %s.") % self.name)
        if self.hold_started_at:
            self.hold_hours += (fields.Datetime.now() - self.hold_started_at).total_seconds() / 3600.0
        self.write({"hold_started_at": False})
        self._resume_clock("resumed")
        self._set_state(self.pre_hold_state or "in_progress", note=_("Resumed"))
        return True

    # =========================================================== PO / money
    def action_added_for_payment(self):
        """Accounts team marks the ticket as "added for payment".

        This is NOT a payment record - no amount, reference or date is asked
        here. The team only attaches a proof (e.g. screenshot of the email /
        payment intimation) that the payout has been initiated. The ticket
        stays with the accounts team and the payment clock pauses until the
        actual amount is recorded through "Record Payment".
        """
        self.ensure_one()
        if self.state != "payment_pending" or not self.can_vet_invoice:
            raise UserError(_(
                "Only the Accounts team holding this ticket can mark it added for payment."))
        if self.amount_due <= 0:
            raise UserError(_("There is no remaining balance to mark for payment."))
        return {
            "name": _("Added for Payment"),
            "type": "ir.actions.act_window",
            "res_model": "svcticket.added.for.payment.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_ticket_id": self.id},
        }

    def action_record_payment(self):
        self.ensure_one()
        if not self.can_record_payment:
            raise UserError(_("Only an Accounts team member or lead can record a payment."))
        if self.amount_due <= 0:
            raise UserError(_("There is no remaining balance to pay."))
        return self._wizard(
            "svcticket.payment.wizard",
            _("Record Payment"),
            {"ticket_id": self.id},
        )

    def action_submit_invoice(self):
        self.ensure_one()
        open_states = (
            "new", "acknowledged", "in_progress", "hold_requested",
            "on_hold", "po_pending", "payment_pending",
        )
        if self.state not in open_states:
            raise UserError(_("You can submit an invoice only on an open ticket."))
        if not self.can_submit_invoice:
            raise UserError(_(
                    "Only the PO Team or the ticket's Home Facility Team can submit an invoice."))
        if not self.amount_total:
            raise UserError(_("There is no approved PO to invoice against."))
        return self._wizard(
            "svcticket.invoice.wizard",
            _("Submit Tax Invoice"),
            {"ticket_id": self.id},
        )

    # ============================================================ closing
    def action_mark_all_invoices_accepted(self):
        self.ensure_one()
        if not self.can_vet_invoice:
            raise UserError(_(
                "Only the Accounts team holding this ticket can confirm all invoices are accepted."))
        if not self.invoice_record_ids:
            raise UserError(_("There are no submitted invoice records to confirm."))

        self.write({
            "invoice_accepted": True,
            "invoice_accepted_at": fields.Datetime.now(),
            "invoice_accepted_by": self.env.user.id,
            "invoice_reject_reason": False,
        })
        self.message_post(body=_(
            "Accounts confirmed that all invoices have been accepted. Confirmed by %s."
        ) % self.env.user.name)
        self._log_event("invoice", note=_("all invoices accepted"))
        self._mail_invoice_accepted(self.invoice_number or "")
        return True

    def action_reject_invoice(self):
        for ticket in self:
            if not (ticket.can_vet_invoice
                    or self.env.user.has_group("service_ticket.group_manager")):
                raise UserError(_(
                    "Only the accounts team holding %s can reject its tax invoice.")
                    % ticket.name)
            if not ticket.has_invoice_document:
                raise UserError(_("There is no invoice attached to reject."))
            ticket._log_event("invoice", note=_("rejected"))
        return {
            "type": "ir.actions.act_window",
            "name": _("Reject Invoice"),
            "res_model": "svcticket.invoice.reject.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_ticket_id": self[:1].id},
        }

    def action_mail_docs_requested(self):
        """Hook used by the routing row for "Request Documents"."""
        return self._mail_docs_requested()

    def action_mail_docs_submitted(self):
        return self._mail_docs_submitted()

    def action_resolve(self):
        manager = self.env.user.has_group("service_ticket.group_manager")
        for ticket in self:
            if ticket.state not in ("acknowledged", "in_progress", "payment_pending"):
                raise UserError(_("Only active tickets can be resolved."))
            if not manager and not ticket.can_act:
                raise UserError(_("You do not hold ticket %s.") % ticket.name)
            if not (ticket.resolution_notes or "").strip():
                raise UserError(_("Resolution notes are required."))
            if ticket.amount_total > 0 and not ticket.invoice_accepted:
                raise UserError(_(
                    "The tax invoice has not been accepted by the accounts team yet. "
                    "No invoice, no resolution - that is the point."))
            params = ticket.env["ir.config_parameter"].sudo()
            if params.get_param("svcticket.require_resolution_photo", "1") in ("1", "True", "true"):
                ticket._check_photos("resolution")
            if ticket.amount_total > 0 and not ticket.invoice_accepted:
                raise UserError(_(
                    "The tax invoice has not been accepted by the accounts team yet. "
                    "No invoice, no resolution - that is the point."))
            ticket.write({"resolved_at": fields.Datetime.now()})
            ticket._open_lines().action_close("resolved")
            ticket._log_event("resolved")
            ticket._set_state("resolved", note=_("Resolved"))
            ticket._mail_resolved()
        return True

    def action_waive_balance(self):
        """Write off the remaining balance so the ticket can be closed / audited.

        PO 10,000 - paid 9,000 - waived 1,000 = amount due 0.
        Only the team holding the ticket (or a manager) may waive, and never more
        than what is still due.
        """
        self.ensure_one()
        if self.amount_due <= 0:
            raise UserError(_("There is no balance to waive on %s.") % self.name)
        if not (self.can_act or self.env.user.has_group("service_ticket.group_manager")):
            raise UserError(_("Only the team holding %s can waive its balance.") % self.name)
        return {
            "name": _("Waive Remaining Balance"),
            "type": "ir.actions.act_window",
            "res_model": "svcticket.balance.waive.wizard",
            "view_mode": "form",
            "target": "new",
            "context": {"default_ticket_id": self.id,
                        "default_waive_amount": self.amount_due},
        }

    def action_mark_duplicate(self):
        """Mark the ticket as a duplicate and cancel it - only the category's
        approver may do this."""
        self.ensure_one()
        if not self.can_mark_duplicate:
            raise UserError(_(
                "Only the approver configured on the category '%s' can mark this "
                "ticket as a duplicate.") % (self.category_id.name or _("<none>")))
        if self.is_duplicate:
            raise UserError(_("%s is already marked as a duplicate.") % self.name)
        self.write({"is_duplicate": True})
        # cancel the ticket like a rejection - clock stops, out of Open
        self._open_lines().action_close("cancelled")
        self._set_state("cancelled", note=_("Cancelled as duplicate"))
        self._log_event("duplicate", note=_("Marked as a duplicate by %s.")
                        % self.env.user.name)
        self.message_post(body=_("Marked as a duplicate and cancelled by %s.")
                          % self.env.user.name)
        return True

    def action_close(self):
        manager = self.env.user.has_group("service_ticket.group_manager")
        for ticket in self:
            if ticket.state != "resolved":
                raise UserError(_("Only resolved tickets can be closed."))
            if not manager and not ticket.can_act:
                raise UserError(_("You do not hold ticket %s.") % ticket.name)
            ticket.write({"closed_at": fields.Datetime.now()})
            ticket._log_event("closed")
            ticket._set_state("closed", note=_("Closed"))
        return True

    def action_reopen(self):
        manager = self.env.user.has_group("service_ticket.group_manager")
        for ticket in self:
            if ticket.state not in ("resolved", "closed", "cancelled", "rejected"):
                raise UserError(_("This ticket cannot be reopened."))
            if ticket.state in ("cancelled", "rejected") and not manager:
                raise UserError(_(
                    "Only a Service Ticket administrator can reopen a cancelled "
                    "or rejected ticket."))
            ticket.write({"resolved_at": False, "closed_at": False,
                          "sla_breached": False, "escalation_level": 0})
            ticket._open_clock("facility", note=_("Reopened"))
            ticket._log_event("reopened")
            ticket._set_state("in_progress", note=_("Reopened"))
            # the team that has to pick it up again must be told
            ticket._mail_reopened()
        return True

    def action_cancel(self):
        manager = self.env.user.has_group("service_ticket.group_manager")
        for ticket in self:
            if not manager and not ticket.can_act:
                raise UserError(_("You do not hold ticket %s.") % ticket.name)
            ticket._open_lines().action_close("cancelled")
            ticket._set_state("cancelled", note=_("Cancelled"))
        return True

    # ============================================================== helpers
    def _wizard(self, model, name, context):
        """Open a wizard form, pre-filled with the ticket.

        The web client only pre-fills a new record from context keys that start
        with `default_`. Passing `ticket_id` instead of `default_ticket_id` made
        the form open blank and saving died with "a mandatory field is not set".
        """
        defaults = {key if key.startswith("default_") else "default_" + key: value
                    for key, value in (context or {}).items()}
        return {
            "name": name, "type": "ir.actions.act_window", "res_model": model,
            "view_mode": "form", "target": "new", "context": defaults,
        }

    # ============================================================== crons
    @api.model
    def cron_auto_close(self):
        """Close tickets that were resolved and not reopened within the window."""
        days = int(self.env["ir.config_parameter"].sudo().get_param(
            "svcticket.auto_close_days", RESOLVED_AUTO_CLOSE_DAYS) or RESOLVED_AUTO_CLOSE_DAYS)
        cutoff = fields.Datetime.now() - timedelta(days=days)
        tickets = self.search([("state", "=", "resolved"), ("resolved_at", "<=", cutoff)])
        for ticket in tickets:
            ticket.write({"closed_at": fields.Datetime.now()})
            ticket._log_event("closed", note=_("Auto-closed after %s days") % days)
            ticket._set_state("closed", note=_("Auto-closed"))
        return True

    @api.model
    def cron_payment_reminder(self):
        """Nudge the accounts team about tickets added for payment but not paid."""
        tickets = self.search([("state", "=", "payment_pending"), ("lane_state", "=", "paused")])
        for ticket in tickets:
            accounts = ticket.env["svcticket.team"].sudo().search(
                [("team_type", "=", "account_team"), ("active", "=", True)], limit=1)
            if not accounts:
                continue
            partners = accounts.member_ids.mapped("partner_id") | accounts.lead_ids.mapped("partner_id")
            ticket._send_mail(
                ticket, partners, _("Payment pending: %s") % ticket.name,
                _("<b>%s</b> is added for payment but nothing has been recorded yet.") % ticket.name)
        return True
