import logging

from odoo import _, api, fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

CHECK_STATE_OPTIONS = [
    ('cancelled', 'Cancelled'),
    ('expired', 'Expired'),
]


class ChangeCheckStateWizard(models.TransientModel):
    _name = 'change.check.state.wizard'
    _description = 'Change Check State'

    check_id = fields.Many2one(
        comodel_name='account.check',
        default=lambda self: self._get_default_check(),
    )
    # Selección fija: los estados permitidos para cada cheque se validan en
    # el onchange y en change_stage (port de 17.0 T14290/T17806).
    new_state = fields.Selection(selection=CHECK_STATE_OPTIONS)
    reason = fields.Text()

    def _get_options_for_check(self, account_check):
        return self.with_context(
            active_ids=account_check.ids,
            active_id=account_check.id,
            default_check_id=account_check.id,
        )._load_options()

    def _is_new_state_allowed(self):
        allowed_states = dict(self._get_options_for_check(self.check_id))
        return self.new_state in allowed_states

    def _get_invalid_state_message(self):
        if (
            self.new_state == 'cancelled'
            and self.check_id.internal_type == 'issued'
            and self.check_id.issued_check_state == 'waiting_debit'
        ):
            return _(
                "An issued check waiting for debit cannot be cancelled. "
                "Reverse its payment order or mark it as expired."
            )
        return _(
            "The selected state is not available for this check. "
            "Please choose a valid state."
        )

    @api.onchange('check_id', 'new_state')
    def _onchange_new_state(self):
        # Never mutate self._fields here: the Field object is shared by every
        # request served by the worker, so changing its selection leaks across
        # users and makes create() reject valid values with a ValueError.
        if not self.new_state or not self.check_id:
            return
        if self._is_new_state_allowed():
            return
        message = self._get_invalid_state_message()
        self.new_state = False
        return {
            'warning': {
                'title': _("Invalid state"),
                'message': message,
            }
        }

    def _load_options(self):
        check_id = self.env.context.get("active_ids", False)
        if not check_id and self.env.context.get("default_check_id"):
            check_id = [self.env.context["default_check_id"]]
        if not check_id and self.env.context.get("active_id"):
            check_id = [self.env.context["active_id"]]
        Check = self.env['account.check']
        if check_id and len(check_id) == 1:
            account_check = Check.browse(check_id)
            if account_check.internal_type == 'issued':
                if account_check.issued_check_state == 'draft':
                    return [
                        ('cancelled', 'Cancelled'),
                    ]
                if account_check.issued_check_state == 'waiting_debit':
                    return [
                        ('expired', 'Expired'),
                    ]
            elif account_check.internal_type == 'third_party':
                if account_check.third_party_check_state == 'in_wallet':
                    return [
                        ('expired', 'Expired'),
                    ]

        return [
            ('cancelled', 'Cancelled'),
            ('expired', 'Expired'),
        ]

    @api.model
    def _get_default_check(self):
        """Get active check"""
        check_id = self.env.context.get("active_ids", [])
        if not check_id and self.env.context.get("default_check_id"):
            check_id = [self.env.context["default_check_id"]]
        if not check_id and self.env.context.get("active_id"):
            check_id = [self.env.context["active_id"]]
        Check = self.env['account.check']
        if len(check_id) != 1:
            return Check
        return Check.browse(check_id)

    def change_stage(self):
        if not self.new_state:
            raise UserError(_('You must select the new state for this check.'))
        if not self.check_id:
            raise UserError(_('You must select a check.'))
        if not self._is_new_state_allowed():
            raise UserError(self._get_invalid_state_message())

        if self.new_state == 'cancelled':
            return self.check_id.cancel_check(self.reason)
        if self.new_state == 'expired':
            return self.check_id.expired_check(self.reason)
