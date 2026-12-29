import base64
import logging
from pprint import pformat as pf

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_compare, float_is_zero

_logger = logging.getLogger(__name__)


class AccountPaymentOrder(models.Model):
    _name = 'account.payment.order'
    _description = 'Account payment order'
    _inherit = ['portal.mixin', 'mail.thread', 'mail.activity.mixin']
    _rec_name = 'number'
    _order = 'date DESC'

    def _creation_message(self):
        """Get the creation message to log into the chatter at the record's creation.
        :returns: The message's body to log.
        """
        self.ensure_one()
        doc_name = self.env['ir.model']._get(self._name).name
        apo_type = self.type

        if apo_type == 'payment':
            doc_name = 'Pagos de Proveedores'

        elif apo_type == 'receipt':
            doc_name = 'Pagos de Clientes'

        return _('%s created', doc_name)

    display_name = fields.Char(compute='_compute_display_name', store=True)

    @api.depends('number')
    def _compute_display_name(self):
        for payment in self:
            payment.display_name = payment.number or _('New')

    def default_get(self, fields):
        result = super().default_get(fields)
        # COMPAÑIA
        default_company = self.env.company
        if 'company_id' in fields:
            result['company_id'] = default_company.id

        # REFERENCIA DE PAGO
        if 'reference' in fields:
            default_reference = self.env.context.get('reference', False)
            result['reference'] = default_reference

        # TIPO
        default_type = self.env.context.get('default_type', False)
        if 'type' in fields:
            result['type'] = default_type

        # NOTAS
        if 'narration' in fields:
            default_narration = self.env.context.get('narration', False)
            result['narration'] = default_narration

        # EMPRESA
        default_partner = self.env.context.get('partner_id', False)
        if 'partner_id' in fields:
            result['partner_id'] = default_partner

        # MONTO DE PAGO
        if 'amount' in fields:
            default_amount = self.env.context.get('amount', 0.0)
            result['amount'] = default_amount

        # DIARIO
        domain = [
            ('company_id', '=', default_company.id),
            '|',
            ('currency_id', '=', default_company.currency_id.id),
            ('currency_id', '=', False),
        ]
        if default_type:
            domain.append(('type', '=', default_type))
        default_journal = self.env['account.journal'].search(domain, limit=1)
        if 'journal_id' in fields and default_journal:
            result['journal_id'] = default_journal.id

        if 'payment_rate_currency_id' in fields:
            # No journal given in the context, use company currency as default
            currency = default_company.currency_id
            if default_journal and default_journal.currency_id:
                currency = default_journal.currency_id
            result['payment_rate_currency_id'] = currency.id

        return result

    number = fields.Char(string='Number', copy=False, default=False)
    name = fields.Char(string='Memo', default='')
    narration = fields.Text(string='Notes')
    partner_id = fields.Many2one(
        comodel_name='res.partner',
        string='Partner',
    )
    account_id = fields.Many2one(
        comodel_name='account.account',
        string='Account',
    )
    pay_now = fields.Selection(
        selection=[
            ('pay_now', 'Pay Directly'),
            ('pay_later', 'Pay Later or Group Funds'),
        ],
        default='pay_now',
        string='Payment',
    )
    reference = fields.Char(string='Ref #')
    journal_id = fields.Many2one(
        comodel_name='account.journal',
        string='Journal',
        required=True,
    )
    journal_id_domain = fields.Binary(
        compute='_compute_journal_id_domain',
    )
    move_id = fields.Many2one(
        comodel_name='account.move',
        string='Account Entry',
        copy=False,
        readonly=True,
    )
    move_line_ids = fields.One2many(
        comodel_name='account.move.line',
        related='move_id.line_ids',
        string='Journal Items',
    )
    date = fields.Date(
        string='Date',
        default=lambda self: self._context.get(
            'date', fields.Date.context_today(self)
        ),
    )
    date_due = fields.Date(string="Due Date")
    state = fields.Selection(
        string='Status',
        selection=[
            ('draft', 'Draft'),
            ('cancel', 'Cancelled'),
            ('proforma', 'Pro-forma'),
            ('posted', 'Posted'),
        ],
        default='draft',
        readonly=True,
    )
    currency_id = fields.Many2one(
        comodel_name='res.currency',
        string='Currency',
        compute='_compute_default_journal_currency',
        store=True,
    )
    amount = fields.Float(
        string='Tax Amount',
        digits='Account',
        required=True,
        compute='_compute_amount',
    )
    writeoff_acc_id = fields.Many2one(
        comodel_name='account.account',
        string='Counterpart Account',
    )
    comment = fields.Char(
        string='Counterpart Comment',
        default='Write-Off',
        required=True,
    )
    analytic_id = fields.Many2one(
        comodel_name='account.analytic.account',
        string='Write-Off Analytic Account',
    )
    writeoff_amount = fields.Float(
        string='Difference Amount',
        compute='_compute_writeoff_amount',
        readonly=True,
        help="Computed as the difference between the amount stated "
        "in the voucher and the sum of allocation on the voucher lines.",
    )
    type = fields.Selection(
        string='Default Type',
        selection=[
            ('sale', 'Sale'),
            ('purchase', 'Purchase'),
            ('payment', 'Payment'),
            ('receipt', 'Receipt'),
        ],
    )
    tax_id = fields.Many2one(
        comodel_name='account.tax',
        string='Tax',
        readonly=True,
        domain=[('price_include', '=', False)],
        help="Only for tax excluded from price",
    )
    payment_option = fields.Selection(
        string='Payment Difference',
        required=True,
        selection=[
            ('without_writeoff', 'Keep Open'),
            ('with_writeoff', 'Reconcile Payment Balance'),
        ],
        default='without_writeoff',
        help="This field helps you to choose what you want "
        + "to do with the eventual difference between the paid "
        + "amount and the sum of allocated amounts. You can either "
        + "choose to keep open this difference on the partner's "
        + "account, or reconcile it with the payment(s)",
    )
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        required=True,
        readonly=True,
    )
    company_currency = fields.Many2one(
        related='company_id.currency_id', string='Primary currency'
    )
    pre_line = fields.Boolean(string='Previous Payments ?')
    payment_mode_line_ids = fields.One2many(
        comodel_name='account.payment.mode.line',
        inverse_name='payment_order_id',
        string='Payments Lines',
    )
    line_ids = fields.One2many(
        comodel_name='account.payment.order.line',
        inverse_name='payment_order_id',
        string='Payment Lines',
    )
    income_line_ids = fields.One2many(
        comodel_name='account.payment.order.line',
        inverse_name='payment_order_id',
        string='Credits',
        domain=[('type', '=', 'income')],
        context={'default_type': 'income'},
    )
    debt_line_ids = fields.One2many(
        comodel_name='account.payment.order.line',
        inverse_name='payment_order_id',
        string='Debits',
        domain=[('type', '=', 'debt')],
        context={'default_type': 'debt'},
    )
    payment_rate_currency_id = fields.Many2one(
        comodel_name='res.currency',
        string='Payment Rate Currency',
        required=True,
    )
    payment_rate = fields.Float(
        string='Exchange Rate',
        digits=(12, 6),
        required=True,
        default=1.0,
        help="The specific rate that will be used, in "
        + "this voucher, between the selected currency "
        + "(in 'Payment Rate Currency' field) and the "
        + "voucher currency.",
    )
    is_multi_currency = fields.Boolean(
        string='Multi Currency Voucher',
        compute='_compute_is_multicurrency',
        help="Fields with internal purpose only that depicts "
        "if the voucher is a multi currency one or not",
    )
    invoice_ids = fields.Many2many(
        comodel_name='account.move',
        compute='_compute_invoice_ids',
        string='Invoices',
        readonly=True,
    )
    message = fields.Char()
    # CHECKS FIELDS
    issued_check_ids = fields.One2many(
        comodel_name='account.check',
        inverse_name='payment_order_id',
        string='Issued Checks',
        required=False,
        domain=[('internal_type', '=', 'issued')],
    )
    issued_check_line_ids = fields.One2many(
        comodel_name='account.payment.order.issued.check.line',
        inverse_name='payment_order_id',
        string='Issued Checks',
    )
    third_party_check_receipt_ids = fields.One2many(
        comodel_name='account.check',
        inverse_name='source_payment_order_id',
        string='Third party checks',
        required=False,
        domain=[('internal_type', '=', 'third_party')],
    )
    third_party_check_ids = fields.Many2many(
        comodel_name='account.check',
        relation='third_check_voucher_rel',
        column1='dest_payment_order_id',
        column2='third_check_id',
        string='Third Checks',
    )
    # RETENTION FIELDS
    retention_ids = fields.One2many(
        comodel_name='account.payment.order.retention.line',
        inverse_name='payment_order_id',
        string='Retentions',
        readonly=True,
    )
    date_effective = fields.Date(
        string='Effective Date',
        help="This is the effective date when one give this voucher "
        "to the Supplier",
    )
    receipt_number = fields.Char(
        string='Supplier Receipt Number',
        size=32,
        help="This is the number of the receipt given by the Supplier",
    )
    disable_retentions = fields.Boolean(
        string='Disable Retentions',
        help="Check this if you want to disable automatic "
        "calculation of retention on this payment",
    )
    # OTHER PAYMENTS FIELDS
    concept_line_ids = fields.One2many(
        comodel_name='account.payment.order.concept.line',
        inverse_name='payment_order_id',
        string="Other Concepts",
    )
    other_payment = fields.Boolean(string='Other Payments')
    employee_id = fields.Many2one('hr.employee', string="Employee")
    employee_payment = fields.Boolean(string='Employee Payments')
    posted_before = fields.Boolean(default=False)

    @api.model
    def get_views(self, views, options=None):
        res = super().get_views(views, options)
        if (options or {}).get('action_id') in [
            self.env.ref(
                'l10n_ar_eynes.account_customer_payment_order_action'
            ).id,
            self.env.ref('l10n_ar_eynes.other_receipts_action').id,
        ]:
            if toolbar := res['views']['form'].get('toolbar'):
                print_actions = toolbar.get("print")
                certificate_id = self.env.ref(
                    'l10n_ar_eynes.action_print_retention_certificate_qweb'
                ).id
                toolbar['print'] = [
                    action
                    for action in print_actions
                    if action.get("id") != certificate_id
                ]
        return res

    def payment_order_amount_hook(self):
        amount = self.get_payment_lines_amount()
        amount += self.get_issued_checks_amount()
        amount += self.get_third_party_checks_amount()
        amount += self.get_third_party_check_receipts_amount()
        amount += self.get_retentions_amount()
        if (
            any(
                self.debt_line_ids.mapped('amount')
                + self.income_line_ids.mapped('amount')
            )
            or not amount
            or self.disable_retentions
        ):
            return amount
        amount += self.compute_advance_payment_retentions(amount)
        return amount

    def get_payment_lines_amount(self):
        return sum(self.payment_mode_line_ids.mapped('amount'))

    def get_issued_checks_amount(self):
        return sum(self.issued_check_line_ids.mapped('amount'))

    def get_third_party_checks_amount(self):
        return sum(self.third_party_check_ids.mapped('amount'))

    def get_third_party_check_receipts_amount(self):
        return sum(self.third_party_check_receipt_ids.mapped('amount'))

    def get_retentions_amount(self):
        return sum(self.retention_ids.mapped('amount'))

    def get_concept_lines_amount(self):
        return sum(self.concept_line_ids.mapped('amount'))

    @api.depends(
        'retention_ids',
        'third_party_check_ids',
        'third_party_check_receipt_ids',
        'issued_check_line_ids',
        'payment_mode_line_ids',
        'payment_rate',
    )
    def _compute_amount(self):
        for rec in self:
            rec.amount = rec.payment_order_amount_hook()

    @api.depends('type', 'company_id')
    def _compute_journal_id_domain(self):
        for rec in self:
            domain = [('company_id', '=', rec.company_id.id)]
            if rec.type:
                domain.append(('type', '=', rec.type))
            rec.journal_id_domain = domain

    @api.onchange(
        'third_party_check_ids',
        'third_party_check_receipt_ids',
        'issued_check_line_ids',
    )
    def onchange_checks(self):
        issued_checks = self.issued_check_line_ids.mapped('issued_check_id')
        if len(issued_checks) != len(self.issued_check_line_ids):
            raise ValidationError(_("You can't use the same check twice."))

    def compute_advance_payment_retentions(self, amount):
        amount = amount - sum(self.retention_ids.mapped('amount'))
        new_ret_amount = 0.0
        if not amount and not self.disable_retentions:
            self.retention_ids = False
            return amount
        tax_app_obj = self.env['retention.tax.application']
        partner_retentions = self.partner_id._get_retentions_to_apply(self.date)
        create_vals = []
        for advance_ret in self.partner_id.advance_retention_ids:
            if (advance_ret.retention_id, advance_ret.concept_id) in [
                (rtl.retention_id, rtl.concept_id) for rtl in self.retention_ids
            ]:
                continue
            ret_vals = partner_retentions.get(advance_ret.retention_id.id)
            if not ret_vals:
                raise ValidationError(
                    _(
                        "Retention %s is not configured for Partner Fiscal Position %s"
                    )
                    % (
                        advance_ret.retention_id.name,
                        self.partner_id.property_account_position_id.name,
                    )
                )
            taxapp = tax_app_obj.search(
                [
                    # ('retention_tax_id', '=', advance_ret.retention_id.id),
                    # TODO check if need to use this field in the domain
                    ('concept_id', '=', advance_ret.concept_id.id),
                    ('company_id', '=', self.company_id.id),
                ]
            )
            if not taxapp:
                raise ValidationError(
                    _(
                        "Retention Error!\n"
                        "There is no configured Retention Application (%s) "
                        "that corresponds to Concept: %s"
                    )
                    % (
                        advance_ret.retention_id.name,
                        advance_ret.concept_id.name,
                    )
                )
            if len(taxapp) > 1:
                raise ValidationError(
                    _(
                        "Retention Error!\n"
                        "There is more than one Retention Application (%s) configured "
                        "that corresponds to Concept: %s"
                    )
                    % (
                        advance_ret.retention_id.name,
                        advance_ret.concept_id.name,
                    )
                )
            vals = {
                'base': amount,
                'to_pay': amount,
            }
            base, amount, payment_order_base = taxapp.apply_retention(
                self.partner_id,
                ret_vals.get('percent'),
                ret_vals.get('excluded_percent'),
                vals,
                self.date,
            )
            if not amount:
                continue
            retention_line_vals = self._prepare_advanced_payment_retention(
                advance_ret, taxapp, ret_vals, base, amount
            )
            create_vals.append(retention_line_vals)
            new_ret_amount += amount
            _logger.info("Retentions to create 2: %s" % pf(retention_line_vals))
        if create_vals:
            self.retention_ids = [(0, 0, val) for val in create_vals]
        return new_ret_amount

    def _prepare_advanced_payment_retention(
        self, advance_ret, taxapp, ret_vals, base, amount
    ):
        retention_line_vals = {
            'name': advance_ret.retention_id.name,
            'concept_id': advance_ret.concept_id.id,
            'date': self.date,
            'account_id': advance_ret.retention_id.get_retention_account().id,
            'base': base,
            'amount': amount,
            'manual': False,
            'retention_id': advance_ret.retention_id.id,
            'certificate_no': '',
            'taxapp_id': taxapp.id,
            'reg_code': taxapp.reg_code,
            'state_id': advance_ret.retention_id.state_id.id,
            'excluded_percent': ret_vals.get('excluded_percent'),
            'exclusion_date_certificate': ret_vals.get(
                'exclusion_date_certificate'
            ),
        }
        return retention_line_vals

    def calculate_retentions(self):
        self.ensure_one()
        # Computamos todas las retenciones para el voucher
        partner_retentions = self.partner_id._get_retentions_to_apply(self.date)

        retentions = {}
        for partner_ret in list(partner_retentions.values()):
            retention = partner_ret.get('retention')
            if not retention.active:
                _logger.info(
                    "Skipping %s because its account.tax is inactive"
                    % retention.name
                )
                continue
            excluded_percent = partner_ret.get('excluded_percent')
            if excluded_percent == 1.0:
                continue

            res = self.calculate_single_retention(partner_ret)

            # [T15410] Generamos la key. Para "proportional_vat" cada factura
            # genera su propia linea (necesario para el tope/arrastre por
            # factura), asi que se agrega la factura a la key para no
            # confundir eso con una duplicacion real.
            for ret in res:
                key = (
                    ret['retention_id'],
                    ret['concept_id'],
                    ret.get('invoice_id'),
                )
                if key not in retentions:
                    retentions[key] = ret
                else:
                    raise Warning(
                        _(
                            'Something is wrong with retention calculation '
                            'because there are more than one tuple (voucher '
                            'line, retention, concept) applied to this voucher'
                        )
                    )

        return list(retentions.values())

    def calculate_single_retention(self, retention_data):
        def _filter_po_line_applicable(po_line):
            invoice = po_line.move_invoice_id
            destination_shipping = (
                invoice.partner_shipping_id
                or ResPartner.browse(
                    invoice.partner_id.address_get(['delivery']).get('delivery')
                )
            )
            destination_shipping = (
                destination_shipping or po_line.move_line_id.partner_id
            )
            source_shipping = self.env.company.partner_id
            applicable = retention.check_applicable(
                sit_iibb=sit_iibb,
                from_padron=from_padron,
                source_shipping_id=source_shipping,
                destination_shipping_id=destination_shipping,
            )
            return applicable

        self.ensure_one()
        ResPartner = self.env['res.partner']
        retention = retention_data.get('retention')
        activity = retention_data.get('activity_id')
        percent = retention_data.get('percent')
        excluded_percent = retention_data.get('excluded_percent')
        exclusion_date_certificate = retention_data.get(
            'exclusion_date_certificate'
        )
        sit_iibb = retention_data.get('sit_iibb')
        from_padron = retention_data.get('from_padron')

        _logger.info("Aplicando %s ==>" % (retention.name))
        _logger.info(
            f"Actividad: {activity} "
            f"Porcentaje en partner: {percent}. "
            f"Porcentaje de Exclusion: {excluded_percent}"
        )

        income_line_affected = self.income_line_ids.filtered(
            lambda line: line.amount
        )
        debt_line_affected = self.debt_line_ids.filtered(
            lambda line: line.amount
        )
        if retention.jurisdiccion == 'provincial':
            income_line_affected = income_line_affected.filtered(
                lambda po_line: _filter_po_line_applicable(po_line)
            )
            debt_line_affected = debt_line_affected.filtered(
                lambda po_line: _filter_po_line_applicable(po_line)
            )

        all_concepts = {}
        if retention.apply_custom_code:
            payment_code_ctx = {
                'income_lines': income_line_affected,
                'debt_lines': debt_line_affected,
                'payment_order': self,
            }
            retentions = retention.calculate_python_custom_tax(
                # retention_data,
                self.partner_id,
                self,
                origin_vals=payment_code_ctx,
            )

            for retention_vals in retentions:
                concept = retention_vals.get('concept_id')
                if not concept:
                    raise ValidationError(
                        _("Concept must be setted in python code. Retention %s")
                        % retention.name
                    )

                if (
                    retention_vals.get('amount', 0.0) == 0.0
                    and retention.state_id.code != 'R'
                ):
                    continue

                key = (retention.id, concept)
                all_concepts.setdefault(
                    key,
                    {
                        'base': 0.0,
                        'amount': 0.0,
                        'taxapp': None,
                        'move_lines': self.env['account.move.line'],
                        'reg_code': retention_vals.get('reg_code'),
                    },
                )
                all_concepts[key]['base'] += retention_vals.get('base', 0)
                all_concepts[key]['amount'] += retention_vals.get('amount', 0)

                # Agregamos la move_line.
                # En realidad nos interesa la voucher_line,
                # pero a estas alturas todavia no la tenemos
                all_concepts[key]['move_lines'] = (
                    income_line_affected + debt_line_affected
                ).mapped('move_line_id')
        else:
            for po_line in income_line_affected + debt_line_affected:
                move_line = po_line.move_line_id

                # Chequeamos si la factura que corresponde a esta move_line ya
                # tiene una retencion aplicada previa de este tipo en algun pago
                # parcial previo.
                # Por lo tanto, no corresponde retener nuevamente porque sino
                # estariamos aplicando dos veces la misma
                # retencion sobre el pago de una misma factura
                prev_ret_ids = self._check_previous_retentions(
                    retention, move_line
                )

                # Agrupamos por retencion y concepto antes de aplicar la retencion
                # O sea, vamos a calcular las bases para cada
                # (retencion,concepto) y luego aplicamos la retencion

                # Obtenemos el factor desde el total de la deuda contra
                # lo que se pretende pagar
                mla = abs(
                    move_line.amount_currency * self.payment_rate
                    if self.is_multi_currency
                    else move_line.balance
                )
                factor_to_pay = mla / po_line.amount
                factor_unrec = mla / po_line.amount_unreconciled

                _logger.info("Linea a aplicar %s" % (po_line.name))

                retentions = retention._compute_base_retention(
                    self,
                    move_line,
                    factor_to_pay,
                    factor_unrec,
                    prev_ret_ids,
                    po_line.type,
                    sit_iibb,
                    activity=activity,
                )

                for (concept, _invoice), vals in retentions.items():
                    # [T15410] Agrupamos por concepto y factura. El modo
                    # "proportional_vat" se mantiene separado por factura
                    # (no se mezcla con otras facturas del mismo pago),
                    # porque el tope y el arrastre de excedente son
                    # por factura.
                    key = (retention.id, concept)
                    if (
                        vals['taxapp']
                        and vals['taxapp'].calculation_base
                        == 'proportional_vat'
                    ):
                        key = (retention.id, concept, _invoice)
                    all_concepts.setdefault(
                        key,
                        {
                            'base': 0.0,
                            'to_pay': 0.0,
                            'taxapp': vals['taxapp'],
                            'move_lines': self.env['account.move.line'],
                            'vat_taxes': {},
                            'invoice': _invoice,
                            'payment_amount': 0.0,
                        },
                    )
                    all_concepts[key]['base'] += vals['base_unrec']
                    all_concepts[key]['to_pay'] += vals['base_to_pay']
                    all_concepts[key]['vat_taxes'].update(
                        vals.get('vat_taxes', {})
                    )
                    # Monto bruto que efectivamente se esta pagando ahora de
                    # esta factura (no la base neta prorrateada), usado
                    # para topear la retencion "proportional_vat".
                    all_concepts[key]['payment_amount'] += abs(po_line.amount)

                    # Agregamos la move_line.
                    # En realidad nos interesa la voucher_line,
                    # pero a estas alturas todavia no la tenemos
                    if move_line not in all_concepts[key]['move_lines']:
                        all_concepts[key]['move_lines'] += move_line

        # Ahora que tenemos las bases agrupadas por concepto
        # aplicamos el calculo de la retencion
        res = []
        for key, vals in all_concepts.items():
            # [T15410] key es (retention_id, concept) o, para
            # "proportional_vat", (retention_id, concept, invoice) -- se
            # accede por posicion para admitir ambos largos de tupla.
            concept = key[1]
            taxapp = vals['taxapp']
            if taxapp:
                concept = concept.id
                base, amount, payment_order_base = taxapp.apply_retention(
                    move_line.partner_id,
                    percent,
                    excluded_percent,
                    vals,
                    self.date,
                )
            else:
                base = payment_order_base = vals['base']
                amount = vals['amount']

            all_concepts[key]['amount'] = amount

            if amount == 0.0:
                continue

            # La alicuota realmente aplicada puede venir del padron del
            # partner y no de la configuracion de la aplicacion
            percent_applied = 0.0
            if taxapp and taxapp.aliq_type == 'percent':
                percent_applied = taxapp.percent if percent == -1 else percent

            # Creamos las lineas de retencion
            # Creamos la retention.tax.line
            retention_line_vals = {
                'name': retention.name,
                'move_line_ids': [(6, 0, all_concepts[key]['move_lines'].ids)],
                'concept_id': concept,
                'date': self.date,
                'account_id': retention.get_retention_account().id,
                'base': base,
                'amount': amount,
                'base_amount': payment_order_base,
                # [T15410] Necesario para el tope/arrastre por factura del
                # modo "proportional_vat" (ver get_invoice_retained_amount).
                'invoice_id': (
                    all_concepts[key]['invoice'].id
                    if all_concepts[key].get('invoice')
                    else False
                ),
                'manual': False,  # La creamos por sistema
                'retention_id': retention.id,
                'certificate_no': '',
                'taxapp_id': taxapp.id if taxapp else False,
                'reg_code': taxapp.reg_code if taxapp else vals['reg_code'],
                'percent_applied': percent_applied,
                'state_id': retention.state_id.id,
                'excluded_percent': excluded_percent,
                'exclusion_date_certificate': exclusion_date_certificate,
            }
            _logger.info(f'retention created: {pf(retention_line_vals)}')
            res.append(retention_line_vals)
        return res

    def _check_previous_retentions(self, retention, move_line=False):
        # sql = """
        # SELECT rl.id FROM account_journal r
        # JOIN account_payment_order_retention_line rl ON r.id=rl.retention_id
        # JOIN retention_line_move_line_rel rv ON rv.retention_line_id=rl.id
        # JOIN account_move_line ml ON ml.id=rv.move_line_id
        # JOIN account_payment_order po ON po.id=rl.payment_order_id
        # JOIN account_payment_order_line pol
        #     ON pol.move_line_id=ml.id
        #     AND pol.payment_order_id=po.id
        # JOIN account_move mv ON mv.id=ml.move_id
        # WHERE r.id=%(ret_id)s AND po.state='posted'
        #     AND (r.company_id = %(company_id)s OR r.company_id IS NULL)
        # """

        # company = self.default_company()

        # q_params = {
        #     'ret_id': retention.id,
        #     'company_id': company.id,
        # }
        # if move_line:
        #     q_params['move_line_id'] = move_line.id
        #     sql += " AND ml.id=%(move_line_id)s"

        # self.env.cr.execute(sql, q_params)
        # res = self.env.cr.fetchall()

        # line_ids = [r[0] for r in res]
        PaymentOrderLine = self.env['account.payment.order.line']

        payment_order_lines = PaymentOrderLine.search(
            [('move_line_id', '=', move_line.id)]
        ).filtered(lambda line: line.payment_order_id.state == 'posted')

        return payment_order_lines.ids

    def action_clean_lines(self):
        """reset income and debt lines"""
        arba_service = self.env['arba.a122r.service']
        for rec in self:
            if rec.type == 'payment':
                rec._check_arba_retentions_recompute_allowed()
                arba_service.orphan_retention_records(
                    rec.retention_ids.filtered('arba_retention_record_id')
                )
            rec.income_line_ids = [(5, 0, 0)]
            rec.debt_line_ids = [(5, 0, 0)]
            rec.retention_ids = [(5, 0, 0)]
            rec.message = ''

    @api.onchange('journal_id')
    def _onchange_journal_id(self):
        self._payment_rate()
        self.action_clean_lines()

    @api.onchange('date')
    def _payment_rate(self):
        rate = self.currency_id._get_rates(self.company_id, self.date)[
            self.currency_id.id
        ]

        if (
            hasattr(self.currency_id, 'preciated')
            and self.currency_id.preciated
        ):
            rate = 1 / rate

        self.payment_rate = rate

    @api.depends('income_line_ids.invoice_id', 'debt_line_ids.invoice_id')
    def _compute_invoice_ids(self):
        for payment in self:
            income_invs = payment.income_line_ids.mapped('invoice_id')
            debt_invs = payment.debt_line_ids.mapped('invoice_id')
            payment.invoice_ids = income_invs + debt_invs

    @api.depends('journal_id', 'company_id')
    def _compute_default_journal_currency(self):
        for payment in self:
            journal_currency = (
                payment.journal_id and payment.journal_id.currency_id
            )
            company_currency = (
                payment.company_id and payment.company_id.currency_id
            )
            payment.currency_id = journal_currency or company_currency

    @api.depends(
        'debt_line_ids', 'income_line_ids', 'amount', 'concept_line_ids'
    )
    def _compute_writeoff_amount(self):
        for po in self:
            writeoff_amount = po._get_writeoff_amount_hook()
            currency = po.currency_id or po.company_id.currency_id
            po.writeoff_amount = currency.round(writeoff_amount)

    def _get_writeoff_amount_hook(self):
        self.ensure_one()
        debit = credit = 0.0
        sign = self.type == 'payment' and -1 or 1
        for line in self.debt_line_ids:
            debit += line.amount
        for line in self.income_line_ids:
            credit += line.amount
        amount = self.amount - sign * (credit - debit)
        amount -= self.get_concept_lines_amount()
        return amount

    @api.depends('currency_id')
    def _compute_is_multicurrency(self):
        for p in self:
            p.is_multi_currency = p.currency_id != p.company_id.currency_id

    @api.onchange('partner_id')
    def onchange_partner_id(self):
        self.income_line_ids = False
        self.debt_line_ids = False

        if self.journal_id.type in ('sale', 'sale_refund'):
            account_id = self.partner_id.property_account_receivable_id
        elif self.journal_id.type in ('purchase', 'purchase_refund', 'expense'):
            account_id = self.partner_id.property_account_payable_id
        elif self.type in ('sale', 'receipt'):
            account_id = self.journal_id.loss_account_id
        elif self.type in ('purchase', 'payment'):
            account_id = self.journal_id.profit_account_id
        else:
            account_id = (
                self.journal_id.profit_account_id
                or self.journal_id.loss_account_id
            )
        self.account_id = account_id

    @api.onchange('debt_line_ids')
    def onchange_debt_lines(self):
        self.recompute_payment_lines('debt_line_ids')

    @api.onchange('income_line_ids')
    def onchange_income_lines(self):
        self.recompute_payment_lines('income_line_ids')

    def unlink(self):
        """
        Unlink payment orders was moved to api.ondelete method
        """
        for voucher in self:
            if voucher.type == 'receipt':
                voucher.third_party_check_ids.unlink()
            voucher.issued_check_line_ids.unlink()
        return super().unlink()

    @api.ondelete(at_uninstall=False)
    def _check_payment_order_unlink(self):
        self._check_retentions_unlinkable()

        invalid_states = self.filtered(
            lambda r: r.state not in ['draft', 'cancel']
        )
        if invalid_states:
            raise ValidationError(
                _(
                    "Error!\nYou can't unlink a posted payment order.\n"
                    "First you should unreconcile it."
                )
            )

    def _check_retentions_unlinkable(self):
        for voucher in self:
            u_rets = voucher.retention_ids.filtered(lambda x: not x.unlinkable)
            if u_rets:
                raise ValidationError(
                    _(
                        "Error!\nVoucher %(voucher_name)s [id: %(voucher_id)s] "
                        "has Unlinkable Retentions:\n%(retentions)s",
                        voucher_name=voucher.number,
                        voucher_id=voucher.id,
                        retentions=("\n").join(
                            ["%s [id: %s]" % (r.name, r.id) for r in u_rets]
                        ),
                    )
                )
        return True

    def _check_partner_set(self):
        if not self.partner_id:
            raise UserError(
                _(
                    "Error!\n"
                    "The Partner must be set to gather accounting information."
                )
            )

    def update_o2m(self, field_str, lines):
        if not hasattr(self, field_str) or not lines:
            return False
        old_lines = getattr(self, field_str)
        new_lines = [
            x
            for x in lines
            if x['move_line_id'] not in old_lines.mapped('move_line_id.id')
        ]
        setattr(self, field_str, [(0, 0, x) for x in new_lines])
        return True

    def gather_income_lines(self):
        self.ensure_one()
        self._check_partner_set()
        account_type = (
            self.type == 'payment' and 'liability_payable' or 'asset_receivable'
        )
        domain = [
            ('balance', '>', 0),
            ('account_id.account_type', '=', account_type),
            ('reconciled', '=', False),
            ('partner_id', '=', self.partner_id.id),
            ('move_id.state', '=', 'posted'),
        ]
        if self.is_multi_currency:
            domain += [('currency_id', '=', self.currency_id.id)]

        moves = self.env['account.move.line'].search(domain)
        lines = self._prepare_income_debt_lines('income', moves)
        return self.update_o2m('income_line_ids', lines)

    def gather_debt_lines(self):
        self.ensure_one()
        self._check_partner_set()
        account_type = (
            self.type == 'payment' and 'liability_payable' or 'asset_receivable'
        )
        domain = [
            ('balance', '<', 0),
            ('account_id.account_type', '=', account_type),
            ('reconciled', '=', False),
            ('partner_id', '=', self.partner_id.id),
            ('move_id.state', '=', 'posted'),
        ]
        if self.is_multi_currency:
            domain += [('currency_id', '=', self.currency_id.id)]

        moves = self.env['account.move.line'].search(domain)
        lines = self._prepare_income_debt_lines('debt', moves)
        return self.update_o2m('debt_line_ids', lines)

    def doesnt_have_residual(self, move_line):
        if move_line.reconciled:
            if self.currency_id == move_line.currency_id:
                if move_line.amount_residual_currency <= 0:
                    return True
            elif move_line.amount_residual <= 0:
                return True
        return False

    def _prepare_income_debt_lines(self, lines_type, move_lines):
        res = []
        for line in move_lines:
            line_data = {}
            if self.doesnt_have_residual(line):
                continue

            amount_original = line.debit or line.credit or 0.0
            sign = lines_type == 'debt' and -1 or 1
            amount_unreconciled = sign * line.amount_residual or 0.0

            line_data = {
                'name': line.move_id.name,
                'invoice_id': line.move_id.id,
                'move_line_id': line.id,
                'account_id': line.account_id.id,
                'amount_original': amount_original,
                'date_original': line.date,
                'date_due': line.date_maturity,
                'amount_unreconciled': amount_unreconciled,
                'currency_id': self.currency_id.id,
                'original_currency_id': self.company_id.currency_id.id,
                'type': lines_type,
            }
            res.append(line_data)
        return res

    def recompute_payment_lines(self, onchange_attr):
        MoveLine = self.env['account.move.line']

        ttype = self.env.context.get('type', 'bank')
        total_credit = total_debit = 0.0
        if ttype == 'payment':
            account_type = 'liability_payable'
            total_debit = self.amount or 0.0
        else:
            total_credit = self.amount or 0.0
            account_type = 'asset_receivable'

        line_ids = getattr(self, onchange_attr)
        the_line = False
        if line_ids:
            for line in line_ids:
                if (
                    line.invoice_id
                    and not line.move_line_id
                    and not line.account_id
                ):
                    the_line = line
        if not the_line:
            return
        line_ids = the_line
        if not self.env.context.get('move_line_ids', False):
            ids = MoveLine.search(
                [
                    ('account_id.account_type', '=', account_type),
                    ('reconciled', '=', False),
                    ('partner_id', '=', self.partner_id.id),
                    ('move_id', '=', line_ids.invoice_id.id),
                ]
            )
        else:
            return

        company_currency = self.journal_id.company_id.currency_id
        invoice_id = self.env.context.get('invoice_id', False)
        account_move_lines = ids.sorted(key=lambda x: -1 * x.id)
        move_lines_found = []

        for line in account_move_lines:
            if self.doesnt_have_residual(line):
                continue

            if invoice_id:
                if line.invoice_id.id == line_ids.invoice_id.id:
                    # if the invoice linked to the voucher
                    # line is equal to the invoice_id in context
                    # then we assign the amount on that line,
                    # whatever the other voucher lines
                    move_lines_found.append(line.id)
            elif self.currency_id == company_currency:
                # otherwise treatments is the same but with other field names
                if line.amount_residual == self.amount:
                    # if the amount residual is equal the amount
                    # voucher, we assign it to that voucher line,
                    # whatever the other voucher lines
                    move_lines_found.append(line.id)
                    break
                # otherwise we will split the voucher amount
                # on each line (by most old first)
                total_credit += line.credit and line.amount_residual or 0.0
                total_debit += line.debit and line.amount_residual or 0.0
            elif self.currency_id == line.currency_id:
                if line.amount_residual_currency == self.amount:
                    move_lines_found.append(line.id)
                    break
                line_residual = line.amount_residual

                total_credit += line.credit and line_residual or 0.0
                total_debit += line.debit and line_residual or 0.0

        # voucher line creation
        res = self._prepare_income_debt_lines(
            onchange_attr == 'debt_line_ids' and 'debt' or 'income',
            account_move_lines,
        )

        if res:
            setattr(self, onchange_attr, [(0, 0, x) for x in res])
            setattr(
                self, onchange_attr, getattr(self, onchange_attr) - line_ids
            )
        else:
            setattr(self, onchange_attr, False)

    @api.onchange('payment_rate')
    def onchange_payment_rate(self):
        """
        Decidimos que para Clientes (recibos) la moneda predominante es la de
        la compañía ($) y para Proveedores (órdenes de pago) la moneda predominante es la extranjera (u$s)
        Por lo tanto al cambiar la tasa de cambio:
            Si es un Recibo:
                Se actualiza el monto en moneda extranjera (converte los pesos a u$s con la nueva tasa)
            Si es una Órden de Pago:
                Se actualiza el monto en moneda local (converte los u$s a $ con la nueva tasa)
        """
        if not self.payment_rate:
            raise ValidationError(_("Currency rate can't be zero"))
        if self.type in ('receipt', 'sale'):
            for line in self.payment_mode_line_ids:
                line.onchange_amount()
            for line in self.income_line_ids + self.debt_line_ids:
                line.onchange_amount()
            for line in self.concept_line_ids:
                line.onchange_amount()
        else:
            for line in self.payment_mode_line_ids:
                line.onchange_amount_currency()
            for line in self.income_line_ids + self.debt_line_ids:
                line.onchange_amount_currency()
            for line in self.concept_line_ids:
                # Sin importe en moneda (líneas anteriores al campo) manda el
                # importe en pesos: si no, quedaría en cero.
                if line.amount_currency:
                    line.onchange_amount_currency()
                else:
                    line.onchange_amount()

    @api.onchange(
        'income_line_ids', 'debt_line_ids', 'disable_retentions', 'date'
    )
    def onchange_lines(self):
        arba_service = self.env['arba.a122r.service']
        for po in self:
            if po.type != 'payment':
                return

            po._check_arba_retentions_recompute_allowed()
            arba_service.orphan_retention_records(
                po.retention_ids.filtered('arba_retention_record_id')
            )
            po.retention_ids = [(5, 0, 0)]

            if not po.disable_retentions:
                if any(
                    self.debt_line_ids.mapped('amount')
                    + self.income_line_ids.mapped('amount')
                ):
                    vals = po.calculate_retentions()
                    po.retention_ids = [(0, 0, val) for val in vals]
                else:
                    if po.amount:
                        po.compute_advance_payment_retentions(po.amount)

    def get_next_sequence(self, consume=False):
        if not self.journal_id.sequence_id:
            raise ValidationError(
                _(
                    "Journal %(journal)s does not have a sequence configured",
                    journal=self.journal_id.name,
                )
            )
        if not self.journal_id.sequence_id.active:
            raise UserError(
                _(
                    'Configuration Error!\n'
                    'Please activate the sequence of selected journal!'
                )
            )

        number_next = self.journal_id.sequence_id.number_next
        if consume:
            number_next = self.journal_id.sequence_id.next_by_id()
        return number_next

    def _check_lines_not_reconciled(self):
        for line in self.income_line_ids + self.debt_line_ids:
            if line.amount > 0:
                if self.currency_id == line.move_line_id.currency_id:
                    amount_residual = abs(
                        line.move_line_id.amount_residual_currency
                    )
                    amount_to_compare = (
                        abs(line.amount_currency)
                        if self.is_multi_currency
                        else abs(line.amount)
                    )
                else:
                    amount_residual = abs(line.move_line_id.amount_residual)
                    amount_to_compare = abs(line.amount)
                if line.move_line_id.reconciled:
                    raise ValidationError(
                        _(
                            "Invoice '%s' is already reconciled, "
                            "you cannot validate this payment order."
                        )
                        % line.move_line_id.move_id.name
                    )
                elif amount_to_compare > amount_residual:
                    raise ValidationError(
                        _(
                            "Invoice '%s' residual amount is lower that actual payment, "
                            "you cannot validate this payment order."
                        )
                        % line.move_line_id.move_id.name
                    )
        return True

    def proforma_voucher(self):
        self.ensure_one()
        # Chequeamos si la writeoff_amount no es negativa
        if round(self.writeoff_amount, 2) < 0.0:
            raise ValidationError(
                _(
                    'Cannot validate a voucher with negative amount. Please check '
                    'that Writeoff Amount is not negative.'
                )
            )
        if self.amount == 0.0 and not self._get_income_amount():
            raise ValidationError(
                _(
                    "You cannot validate a voucher with amount of 0.0 "
                    "and no income lines"
                )
            )
        if self.payment_rate == 0.0:
            raise ValidationError(
                _("You cannot validate a voucher with a payment rate of 0.0")
            )

        self._check_lines_not_reconciled()
        self._clean_payment_lines()
        try:
            move_id = self.action_move_line_create()
        except Exception as e:
            self.cancel_voucher()
            self.action_cancel_draft()
            vals = {
                'move_id': False,
                'state': 'draft',
            }
            if not self.posted_before:
                vals['number'] = False
            self.write(vals)
            self.flush_recordset()

            context = dict(self._context or {})
            context["message"] = str(e)
            view = self.env.ref("popup_messages.message_wizard")
            view_id = view and view.id or False
            return {
                'name': _('Error'),
                'type': 'ir.actions.act_window',
                'view_mode': 'form',
                'res_model': 'message.wizard',
                'views': [(view_id, 'form')],
                'view_id': view_id,
                'target': 'new',
                'context': context,
            }
        retention_vals = {
            'unlinkable': False,
            'base': self.amount,
        }
        self.retention_ids.write_defaults(
            retention_vals, self.disable_retentions
        )
        vals = {
            'move_id': move_id,
            'state': 'posted',
            'posted_before': True,
        }
        if not self.posted_before:
            # El número ya se consumió en account_move_get y es el nombre del
            # asiento: se reusa (port de 17.0 T13460).
            vals['number'] = self.number
        self.write(vals)
        return True

    def _get_income_amount(self):
        self.ensure_one()
        return sum(self.income_line_ids.mapped('amount'))

    def _clean_payment_lines(self):
        for payment_line in self.payment_mode_line_ids:
            if payment_line.amount == 0:
                payment_line.unlink()
        return True

    def action_move_line_create(self):
        '''
        Confirm the vouchers given in ids and create
        the journal entries for each of them
        '''
        if self.move_id:
            return

        company_currency = self._get_company_currency()
        current_currency = self._get_current_currency()
        # But for the operations made by _convert_amount, we always need to give the date in the context  # noqa
        ctx = {
            'date': self.date,
            'check_move_validity': False,
            'skip_invoice_sync': True,
        }

        move_recordset = (
            self.env['account.move']
            .with_context(**ctx)
            .create(self.account_move_get())
        )
        name = move_recordset.name
        move_id = move_recordset.id

        line_total = 0.0
        rec_list_ids = []
        if self.type in ('payment', 'receipt'):
            # Creamos las lineas contables de todas las formas de pago, etc  # noqa
            move_line_vals = self.create_move_lines(move_id)
            for vals in move_line_vals:
                line_total += vals['debit'] - vals['credit']
                rec_list_ids.append(vals)
        else:
            # Create the first line of the voucher
            move_line_brw = self.first_move_line_get(
                move_id, company_currency, current_currency
            )
            line_total = move_line_brw['debit'] - move_line_brw['credit']
            rec_list_ids.append(move_line_brw)

        if self.type == 'sale':
            line_total = line_total - self.amount
        elif self.type == 'purchase':
            line_total = line_total + self.amount
        # Create one move line per voucher line where amount is not 0.0
        line_total, amls_to_reconcile = self.with_context(
            **ctx
        ).voucher_move_line_create(line_total, move_id)

        for line in self.concept_line_ids:
            if not line.amount:
                continue

            if line.payment_order_id.type == 'payment':
                amount = line.amount
            else:
                amount = line.amount * (-1)

            move_line_val = {
                'journal_id': self.journal_id.id,
                'name': line.name or '/',
                'account_id': line.account_id.id,
                'move_id': move_id,
                'partner_id': self.partner_id.id,
                'currency_id': self.currency_id.id,
                'credit': 0.0,
                'debit': 0.0,
                'date': self.date,
            }
            if amount < 0:
                amount = -amount
                line_total -= amount
                move_line_val['credit'] = amount
            else:
                line_total += amount
                move_line_val['debit'] = amount
            if self.is_multi_currency:
                sign = -1 if move_line_val['credit'] else 1
                move_line_val['amount_currency'] = sign * abs(
                    line._get_amount_currency()
                )
            rec_list_ids.append(move_line_val)

        # Create the writeoff line if needed
        ml_writeoff = self.writeoff_move_line_get(line_total, move_id, name)
        if ml_writeoff:
            rec_list_ids.append(ml_writeoff)

        self.env['account.move.line'].with_context(**ctx).create(rec_list_ids)
        # We post the voucher.
        # Si falla contabilizar o conciliar, no dejar un asiento suelto: se
        # deshace la conciliación y se borra el asiento antes de relanzar el
        # error original (port de 17.0 T14992).
        try:
            move_recordset.action_post()
            # We automatically reconcile the account move lines.
            for move_lines in amls_to_reconcile:
                if len(move_lines) >= 2:
                    move_lines.reconcile()
        except Exception:
            try:
                with self.env.cr.savepoint():
                    move_recordset.line_ids.remove_move_reconcile()
                    if move_recordset.state == 'posted':
                        move_recordset.button_cancel()
                    move_recordset.with_context(force_delete=True).unlink()
            except Exception:
                _logger.exception(
                    "No se pudo deshacer el asiento %s de la orden de pago %s",
                    move_recordset.ids,
                    self.ids,
                )
            raise

        # Borramos las lineas que estan en 0
        for line in self.line_ids:
            if not line.amount:
                line.unlink()

        return move_id

    def _get_company_currency(self):
        return self.journal_id.company_id.currency_id

    def _get_current_currency(self):
        return self.currency_id or self._get_company_currency()

    def account_move_get(self):
        '''
        This method prepare the creation of the
        account move related to the given voucher.
        :param voucher_id: Id of voucher for which
         we are creating account_move.
        :return: mapping between fieldname and value of account move to create
        :rtype: dict
        '''
        if not self.number:
            # Se consume la secuencia acá para que el asiento y la orden de
            # pago lleven el mismo número (port de 17.0 T13460).
            self.number = self.get_next_sequence(consume=True)
        if not self.reference:
            ref = self.number.replace('/', '')
        else:
            ref = self.reference

        move = {
            'name': self.number,
            'journal_id': self.journal_id.id,
            'partner_id': self.partner_id.id,
            'narration': self.narration,
            'date': self.date,
            'ref': ref,
            'move_type': 'entry',
        }
        return move

    def prepare_retention_values(self, voucher):
        ret_vals = {
            'voucher_number': voucher.number,
            'partner_id': voucher.partner_id.id,
        }
        return ret_vals

    def create_move_line_hook(self, move_id):
        move_lines = []

        if self.type in ('sale', 'receipt'):
            for check in self.third_party_check_receipt_ids:
                if check.amount == 0.0:
                    continue

                res = check.third_party_create_voucher_move_line(self)
                res['move_id'] = move_id
                move_lines.append(res)
                check.to_wallet()

        elif self.type in ('purchase', 'payment'):
            # Cheques recibidos de terceros que los damos a un proveedor
            for check in self.third_party_check_ids:
                if check.amount == 0.0:
                    continue

                res = check.third_party_create_voucher_move_line(self)
                res['move_id'] = move_id
                move_lines.append(res)
                check.check_delivered()

            # Cheques propios que los damos a un proveedor
            for check in self.issued_check_ids:
                if check.amount == 0.0:
                    continue

                res = check.issued_create_voucher_move_line()
                res['move_id'] = move_id
                res['issued_check_id'] = check.id
                move_lines.append(res)

                if check.type in ['common', 'deferred']:
                    state = 'waiting_debit'
                else:
                    state = 'debited'

                vals = {
                    'issued_check_state': state,
                    'payment_move_id': move_id,
                    'receiving_partner_id': self.partner_id.id,
                }

                if not check.origin:
                    vals['origin'] = self.reference

                if not check.issue_date:
                    vals['issue_date'] = self.date
                check.write(vals)

        self.validate_retentions_sequence()
        for ret in self.retention_ids:
            res = ret.create_voucher_move_line()
            if res:
                res['move_id'] = move_id
                move_lines.append(res)

            # Write voucher values in the retention tax line using method
            ret_vals = self.prepare_retention_values(self)
            ret.write(ret_vals)
        return move_lines

    def validate_retentions_sequence(self):
        """We validate that every retention has a sequence
        before so it doesn't modify sequence number
        """
        ret_tax = self.retention_ids.mapped('retention_id')
        retentions_without_sequence = (
            self.env['account.journal']
            .search([('tax_id', 'in', ret_tax.ids)])
            .filtered(lambda ret: not ret.sequence_id.id)
        )
        if retentions_without_sequence:
            raise ValidationError(
                _("This journals doesnt have a sequence established:\n%s")
                % retentions_without_sequence.mapped('name')
            )

    def _create_move_line_payment(
        self,
        move_id,
        name,
        journal_id,
        amount,
        amount_currency,
    ):
        if not self.is_multi_currency:
            amount_currency = abs(amount)
        else:
            amount_currency = abs(amount_currency)
        debit = credit = 0.0
        if self.type in ('purchase', 'payment'):
            if amount < 0:
                debit = -amount
            else:
                credit = amount
        elif self.type in ('sale', 'receipt'):
            if amount < 0:
                credit = -amount
            else:
                debit = amount
        sign = debit - credit < 0 and -1 or 1

        name = name + ' - ' if name else ''
        if self.reference:
            name += 'Ref: ' + self.reference + ' - '
        name += self.number

        # Fallback to the suspense account if the journal doesnt have an account defined
        # If not, raise a legible error to the user to configure it
        account = (
            journal_id.suspense_account_id
            or journal_id.company_id.account_journal_suspense_account_id
        )
        if not account:
            raise ValidationError(
                _(
                    "El diario '%s' necesita una Cuenta de Suspenso (diario o empresa)"
                    " para publicar líneas de pago. Por favor, configure una y vuelva a intentarlo."
                )
                % journal_id.display_name
            )

        move_line = {
            'name': name,
            'debit': debit,
            'credit': credit,
            'account_id': account.id,
            'move_id': move_id,
            'journal_id': self.journal_id.id,
            'partner_id': self.partner_id.id,
            'currency_id': self._get_current_currency().id,
            'date': self.date,
            'date_maturity': self.date_due,
            'reconciled': False,
            'amount_currency': sign * amount_currency,
            'currency_rate': self.payment_rate,
        }
        return move_line

    def create_move_lines(self, move_id):
        total_debit = total_credit = 0.0
        # TODO: is there any other alternative then the voucher type ??
        # ANSWER: We can have payment and receipt "In Advance".
        # TODO: Make this logic available.
        # -for sale, purchase we have but for the payment and receipt we do not have as based on the bank/cash journal we can not know its payment or receipt  # noqa
        if self.type in ('purchase', 'payment'):
            total_credit = self.amount
        elif self.type in ('sale', 'receipt'):
            total_debit = self.amount

        # Creamos una move_line por payment_line
        move_lines = []
        for pml in self.payment_mode_line_ids:
            if pml.amount == 0.0:
                continue

            move_lines.append(
                self._create_move_line_payment(
                    move_id,
                    pml.name or pml.payment_mode_id.name,
                    pml.payment_mode_id,
                    pml.amount,
                    pml.amount_currency,
                )
            )

        # Creamos un hook para agregar los demas asientos contables de otros modulos  # noqa
        move_lines += self.create_move_line_hook(move_id)

        # Recorremos las lineas para  hacer un chequeo de debit y credit contra total_debit y total_credit  # noqa
        amount_credit = 0.0
        amount_debit = 0.0
        for line in move_lines:
            _logger.info(f"line created: {pf(line)}")
            amount_credit += line['credit']
            amount_debit += line['debit']

        if round(amount_credit, 3) != round(total_credit, 3) or round(
            amount_debit, 3
        ) != round(total_debit, 3):
            if self.type in ('purchase', 'payment'):
                amount_credit -= amount_debit
                amount_debit -= amount_debit
            else:
                amount_debit -= amount_credit
                amount_credit -= amount_credit
            if round(amount_credit, 3) != round(total_credit, 3) or round(
                amount_debit, 3
            ) != round(total_debit, 3):
                _logger.info(
                    f'amount credit: {round(amount_credit, 3)} | '
                    f'total credit: {round(total_credit, 3)}'
                )
                _logger.info(
                    f'amount debit: {round(amount_debit, 3)} | '
                    f'total debit: {round(total_debit, 3)}'
                )
                raise UserError(
                    _(
                        "Voucher Error!\n"
                        "Voucher Paid Amount and sum of different payment "
                        "mode must be equal"
                    )
                )
        return move_lines

    def first_move_line_get(self, move_id, company_currency, current_currency):
        """
        Return a dict to be use to create the
        first account move line of given voucher.
        :param voucher_id: Id of voucher what we are creating account_move.
        :param move_id: Id of account move where this line will be added.
        :param company_currency: id of currency of the
         company to which the voucher belong
        :param current_currency: id of currency of the voucher
        :return: mapping between fieldname and
         value of account move line to create
        :rtype: dict
        """
        debit = credit = 0.0
        # TODO: is there any other alternative then the voucher type ??
        # ANSWER: We can have payment and receipt "In Advance".
        # TODO: Make this logic available.
        # -for sale, purchase we have but for the payment and
        # receipt we do not have as based on the bank/cash
        # journal we can not know its payment or receipt
        if self.type in ('purchase', 'payment'):
            credit = self.amount
        elif self.type in ('sale', 'receipt'):
            debit = self.amount
        if debit < 0:
            credit = -debit
            debit = 0.0
        if credit < 0:
            debit = -credit
            credit = 0.0
        sign = debit - credit < 0 and -1 or 1
        # set the first line of the voucher
        move_line = {
            'name': self.name or '/',
            'debit': debit,
            'credit': credit,
            'account_id': self.account_id.id,
            'move_id': move_id,
            'journal_id': self.journal_id.id,
            'partner_id': self.partner_id.id,
            'currency_id': company_currency != current_currency
            and current_currency.id
            or False,
            'amount_currency': (
                sign * abs(self.amount)
                if company_currency != current_currency
                else 0.0
            ),
            'date': self.date,
            'date_maturity': self.date_due,
        }
        return move_line

    def _convert_amount(self, amount):
        return self.currency_id.compute(amount, self.company_id.currency_id)

    def voucher_move_line_create(self, line_total, move_id):
        tot_line = line_total
        rec_lst_ids = []

        date = self.read(['date'])[0]['date']
        self = self.with_context(date=date)
        prec = self.env['decimal.precision'].precision_get('account')
        for line in self.line_ids:
            if not line.amount and not (
                line.move_line_id
                and not float_compare(
                    line.move_line_id.debit,
                    line.move_line_id.credit,
                    precision_digits=prec,
                )
                and not float_compare(
                    line.move_line_id.debit, 0.0, precision_digits=prec
                )
            ):
                continue
            sign = line.type == 'debt' and 1 or -1
            amount = line.amount
            if line.amount == line.amount_unreconciled:
                if not line.move_line_id:
                    raise UserError(
                        _(
                            "Wrong voucher line\n"
                            "The invoice you are willing to "
                            "pay is not valid anymore."
                        )
                    )

            move_line_val = {
                'journal_id': self.journal_id.id,
                'name': line.invoice_id.name or '/',
                'account_id': line.account_id.id,
                'move_id': move_id,
                'partner_id': self.partner_id.id,
                'currency_id': self.currency_id.id,
                'credit': 0.0,
                'debit': 0.0,
                'date': self.date,
                'reconciled': False,
                'amount_currency': 0.0,
            }

            if line.type == 'debt':
                move_line_val['debit'] = amount
                tot_line += amount
            else:
                move_line_val['credit'] = amount
                tot_line -= amount

            move_line_val['amount_currency'] = sign * amount
            if self._get_current_currency() != self._get_company_currency():
                move_line_val['amount_currency'] = sign * line.amount_currency

            if self.tax_id and self.type in ('sale', 'purchase'):
                move_line_val.update(
                    {
                        'account_tax_id': self.tax_id.id,
                    }
                )

            new_aml = self.env['account.move.line'].create(move_line_val)

            if line.move_line_id:
                # Save relation to original aml to make reconcilation.
                rec_lst_ids.append(line.move_line_id + new_aml)

        return tot_line, rec_lst_ids

    def writeoff_move_line_get(self, line_total, move_id, name):
        move_line = {}

        if not self.currency_id.is_zero(line_total):
            # fallback on account of voucher
            account_id = self.account_id.id
            write_off_name = ''
            if self.payment_option == 'with_writeoff':
                account_id = self.writeoff_acc_id.id
                write_off_name = self.comment
            elif self.partner_id:
                if self.type in ('sale', 'receipt'):
                    account_id = (
                        self.partner_id.property_account_receivable_id.id
                    )
                else:
                    account_id = self.partner_id.property_account_payable_id.id
            line_total_cur = self.currency_id.round(
                line_total / self.payment_rate
            )
            move_line = {
                'name': write_off_name or name,
                'account_id': account_id,
                'move_id': move_id,
                'partner_id': self.partner_id.id,
                'date': self.date,
                'balance': line_total * -1,
                'amount_currency': line_total_cur * -1,
                'currency_id': self.currency_id.id,
                'currency_rate': self.payment_rate,
            }
        return move_line

    def cancel_voucher(self):
        for payment in self:
            if payment.move_id:
                payment.move_id.line_ids.remove_move_reconcile()
                payment.move_id.button_cancel()
                payment.move_id.with_context(force_delete=True).unlink()
        self.write(
            {
                'state': 'cancel',
                'move_id': False,
            }
        )

        for voucher in self:
            # Volvemos a borrador los cheques de tercero en recibos
            voucher.third_party_check_receipt_ids.return_to_draft()

            # Volvemos a cartera los cheques de tercero en órdenes de pago
            voucher.third_party_check_ids.return_wallet()

            # Cancelamos los cheques emitidos
            issued_checks = voucher.issued_check_ids
            issued_checks.cancel_check(reason=_("Payment Order Cancelled"))

            voucher.retention_ids.write(
                {
                    'unlinkable': True,
                }
            )
        return True

    def action_cancel_draft(self):
        for voucher in self:
            # A draft los cheques emitidos
            issued_checks = voucher.issued_check_ids
            issued_checks.write({'issued_check_state': 'draft'})

        self.write({'state': 'draft'})
        return True

    def is_payment(self):
        return self.type in ('purchase', 'payment')

    def is_receipt(self):
        return self.type in ('sale', 'receipt')

    def render_report(self, report_name, report_id):
        retention_report_id = self.env.ref('l10n_ar_eynes.' + report_id)
        generated_report = retention_report_id._render_qweb_pdf(
            report_ref='l10n_ar_eynes.' + report_id, res_ids=self.id
        )
        data_record = base64.b64encode(generated_report[0])
        ir_values = {
            'name': _(report_name),
            'type': 'binary',
            'datas': data_record,
            'store_fname': data_record,
            'mimetype': 'application/pdf',
            'res_model': 'account.payment.order',
            'res_id': self.id,
        }
        return self.env['ir.attachment'].sudo().create(ir_values)

    def send_email(self):
        IrAttachment = self.env['ir.attachment']

        if len(self) > 1:
            raise UserError(_('You can send only one Payment Order per email.'))

        if self.state != 'posted':
            raise UserError(
                _('You can send by email only posted Payment Orders.')
            )

        ctx = self.env.context.copy()
        if self.type == 'payment':
            payment_order_name = 'Órden de Pago'
            template_supplier = self.env.ref(
                'l10n_ar_eynes.mail_template_data_payment_order_suppliers'
            )
            ctx.update(
                {
                    'default_use_template': bool(template_supplier.id),
                    'default_template_id': template_supplier.id,
                }
            )
        else:
            payment_order_name = 'Recibo'
            template = self.env.ref(
                'l10n_ar_eynes.mail_template_data_payment_order'
            )
            ctx.update(
                {
                    'default_use_template': bool(template.id),
                    'default_template_id': template.id,
                }
            )

        payment_order_pdf = IrAttachment.search(
            [
                ('res_model', '=', 'account.payment.order'),
                ('res_id', '=', self.id),
                ('name', '=', payment_order_name),
            ],
            order='create_date desc',
            limit=1,
        )
        retention_certificate_pdf = IrAttachment.search(
            [
                ('res_model', '=', 'account.payment.order'),
                ('res_id', '=', self.id),
                ('name', '=', 'Certificado de retención'),
            ],
            order='create_date desc',
            limit=1,
        )

        if not payment_order_pdf:
            payment_order_pdf = self.render_report(
                payment_order_name, 'action_print_payment_order_qweb'
            )

        attachments = [payment_order_pdf.id]

        if (
            not retention_certificate_pdf
            and self.type == 'payment'
            and len(self.retention_ids) > 0
        ):
            retention_certificate_pdf = self.render_report(
                'Certificado de retención',
                'action_print_retention_certificate_qweb',
            )
        if retention_certificate_pdf:
            attachments.append(retention_certificate_pdf.id)

        ctx.update(
            {
                'default_composition_mode': 'comment',
                'custom_layout': 'mail.mail_notification_light',
                'default_attachment_ids': attachments,
            }
        )

        # Fix para enviar mail cuando se ingresa al pago desde la factura
        if ctx.get('active_model') == 'account.move':
            ctx.pop('active_id', '')
            ctx.pop('active_ids', '')
            ctx.pop('active_model', '')

        return {
            'type': 'ir.actions.act_window',
            'name': _('Send payment order by email'),
            'view_type': 'form',
            'view_mode': 'form',
            'res_model': 'mail.compose.message',
            'target': 'new',
            'context': ctx,
        }

    _unique_number = models.Constraint(
        "UNIQUE(type, number, journal_id)",
        _("Number must be unique"),
    )


class AccountPaymentOrderLine(models.Model):
    _name = 'account.payment.order.line'
    _description = 'voucher lines'
    _order = "move_line_id"

    name = fields.Char(string='description', default='')
    payment_order_id = fields.Many2one(
        comodel_name='account.payment.order',
        string='payment order',
        ondelete='cascade',
    )
    account_id = fields.Many2one(
        comodel_name='account.account',
        string='account',
    )
    partner_id = fields.Many2one(
        comodel_name='res.partner',
        string='partner',
        related='payment_order_id.partner_id',
    )
    amount = fields.Float(string='amount', digits='Account')
    reconcile = fields.Boolean(string='full reconcile')
    type = fields.Selection(
        selection=[('debt', 'debt'), ('income', 'income')],
        string='dr/cr',
    )
    move_line_id = fields.Many2one(
        comodel_name='account.move.line', string='Journal Item', copy=False
    )
    date_original = fields.Date(
        string='Date', related='move_line_id.date', readonly=True
    )
    account_analytic_id = fields.Many2one(
        comodel_name='account.analytic.account', string='Analytic Account'
    )
    date_due = fields.Date(
        string='Due Date', related='move_line_id.date_maturity', readonly=True
    )
    amount_original = fields.Float(
        string='Original Amount',
        digits='Account',
        compute='_compute_balance',
        store=True,
    )
    amount_unreconciled = fields.Float(
        string='Open Balance',
        digits='Account',
        compute='_compute_balance',
        store=True,
    )
    amount_currency = fields.Float(string='Amount CCY', digits='Account')
    amount_original_currency = fields.Float(
        string='Original Amount CCY',
        digits='Account',
        compute='_compute_balance',
        store=True,
    )
    amount_unreconciled_currency = fields.Float(
        string='Open Balance CCY',
        digits='Account',
        compute='_compute_balance',
        store=True,
    )
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        related='payment_order_id.company_id',
        store=True,
        readonly=True,
    )
    currency_id = fields.Many2one(
        comodel_name='res.currency',
        string='Currency',
        readonly=True,
    )
    original_currency_id = fields.Many2one(
        comodel_name='res.currency',
        string='Currency',
        readonly=True,
    )
    invoice_id = fields.Many2one(
        comodel_name='account.move',
        string='Invoice',
        domain=[('state', '=', 'open')],
    )
    move_invoice_id = fields.Many2one(
        comodel_name='account.move', related='move_line_id.move_id'
    )
    state = fields.Selection(
        string='State', related='payment_order_id.state', readonly=True
    )
    ref = fields.Char(string='Reference', size=64)
    voucher_type_id = fields.Many2one(related='move_invoice_id.voucher_type_id')

    @api.constrains('payment_order_id', 'move_line_id')
    def _check_voucher_not_duplicated(self):
        for line in self:
            if (
                self.env['account.payment.order.line'].search(
                    [
                        ('payment_order_id', '=', line.payment_order_id.id),
                        ('move_line_id', '=', line.move_line_id.id),
                    ]
                )
                - line
            ):
                raise ValidationError(_('Inovice duplicated.'))

    @api.onchange('amount')
    def onchange_amount(self):
        if self.payment_order_id.is_multi_currency:
            amount_computed = self.amount / self.payment_order_id.payment_rate
        else:
            amount_computed = self.amount
        self.amount_currency = amount_computed

    @api.onchange('amount_currency')
    def onchange_amount_currency(self):
        if self.payment_order_id.is_multi_currency:
            amount_computed = (
                self.amount_currency * self.payment_order_id.payment_rate
            )
        else:
            amount_computed = self.amount
        self.amount = amount_computed

    @api.depends('move_line_id')
    def _compute_balance(self):
        for line in self:
            move_line = line.move_line_id
            sign = line.type == 'debt' and -1 or 1

            line.amount_original = move_line.debit or move_line.credit or 0.0
            line.amount_unreconciled = sign * move_line.amount_residual or 0.0

            # Usability Multicurrency fields
            line.amount_original_currency = sign * move_line.amount_currency
            line.amount_unreconciled_currency = (
                sign * move_line.amount_residual_currency
            )

    @api.onchange('reconcile')
    def amount_full_conciliation(self):
        for line in self:
            if not line.reconcile:
                line.amount = 0
                line.amount_currency = 0
            else:
                if line.payment_order_id.is_multi_currency:
                    if self.type in ('receipt', 'sale'):
                        line.amount = line.amount_unreconciled
                    else:
                        line.amount_currency = line.amount_unreconciled_currency
                else:
                    line.amount = line.amount_unreconciled
                    line.amount_currency = 0

    def _check_amount_over_original(self):
        if self.payment_order_id.is_multi_currency:
            _logger.warning(
                'Voucher is multicurrency: Ignoring _check_amount_over_original'
            )
            return None

        prec = self.env['decimal.precision'].precision_get('Account')
        if not (
            0 <= self.amount
            and float_is_zero(
                self.amount_unreconciled - self.amount, precision_digits=prec
            )
            or self.amount < self.amount_unreconciled
        ):
            raise ValidationError(
                _(
                    "Error!\nThe amount assigned to an invoice must not excede "
                    "the unreconciled amount, nor be negative."
                )
            )

    @api.constrains('amount')
    def _check_amount(self):
        for order_line in self:
            order_line._check_amount_over_original()


class AccountPaymentModeLine(models.Model):
    _name = 'account.payment.mode.line'
    _description = 'Payment method lines'

    name = fields.Text(string='Description', help='Payment reference')
    payment_order_id = fields.Many2one(
        comodel_name='account.payment.order', string='Payment Order'
    )
    payment_mode_id = fields.Many2one(
        comodel_name='account.journal', string='Payment Method'
    )
    amount = fields.Float(
        string='Amount',
        digits=(16, 2),
        default=0.0,
        required=False,
        help='Payment amount in the company currency',
    )
    amount_currency = fields.Float(
        string='Amount in Partner Currency',
        digits=(16, 2),
        required=False,
        help='Payment amount in the partner currency',
    )
    currency_id = fields.Many2one(
        comodel_name='res.currency',
        default=lambda s: s._compute_currency_id(),
        string='Currency',
    )
    company_currency = fields.Many2one(
        comodel_name='res.currency',
        string='Company Currency',
        readonly=True,
        default=lambda s: s._get_company_currency(),
    )
    date = fields.Date(
        string='Payment Date', help="This date is informative only."
    )

    def _compute_currency_id(self):
        return self.payment_order_id.currency_id

    @api.onchange('currency_id')
    def onchange_currency_id(self):
        parent = self.payment_order_id

        if self.currency_id.id != parent.company_currency.id:
            amount_computed = self.amount / parent.payment_rate
        else:
            amount_computed = self.amount
        self.amount_currency = amount_computed

    @api.onchange('payment_mode_id')
    def onchange_payment_mode_id(self):
        parent = self.payment_order_id
        self.currency_id = parent.currency_id or parent.company_currency

    @api.onchange('amount')
    def onchange_amount(self):
        if self.payment_order_id.is_multi_currency:
            amount_computed = self.amount / self.payment_order_id.payment_rate
        else:
            amount_computed = self.amount
        self.amount_currency = amount_computed

    @api.onchange('amount_currency')
    def onchange_amount_currency(self):
        if self.payment_order_id.is_multi_currency:
            amount_computed = (
                self.amount_currency * self.payment_order_id.payment_rate
            )
        else:
            amount_computed = self.amount
        self.amount = amount_computed

    @api.model
    def _get_company_currency(self):
        return self.payment_order_id.journal_id.company_id.currency_id


class AccountPaymentOrderRetentionLine(models.Model):
    _name = 'account.payment.order.retention.line'
    _description = 'Retention lines in payment order'

    def default_retention_move_lines(self):
        if (
            self.payment_order_id.disable_retentions
            or not self.is_profit_retention()
        ):
            return []
        return self.create_retention_lines()

    name = fields.Char(string='Retention', size=64)
    date = fields.Date(index=True)
    payment_order_id = fields.Many2one(
        comodel_name='account.payment.order',
        string='Payment Order',
        ondelete='cascade',
    )
    currency_id = fields.Many2one(related='payment_order_id.currency_id')
    currency_rate = fields.Float(related='payment_order_id.payment_rate')
    voucher_number = fields.Char(string='Reference', size=64)
    account_id = fields.Many2one(
        comodel_name='account.account',
        string='Tax Account',
        required=True,
        domain=[
            ('type', 'not in', ['view', 'income', 'closed']),
        ],
    )
    base = fields.Float(digits='Account')
    amount = fields.Float(digits='Account', required=True)
    base_currency = fields.Float(
        digits='Account',
        compute='_compute_base_currency',
        string='Base Currency',
    )
    amount_currency = fields.Float(
        digits='Account',
        compute='_compute_amount_currency',
        string='Amount Currency',
    )
    retention_id_domain = fields.Binary(compute='_compute_retention_id_domain')
    retention_id = fields.Many2one(
        comodel_name='account.tax',
        string='Retention Tax',
        required=True,
        help="Retention configuration used for this retention tax, where "
        "all the configuration resides. Accounts, Tax Codes, etc.",
    )
    retention_type = fields.Selection(
        string='Retention Type',
        related='retention_id.retention_type',
    )
    base_amount = fields.Float(
        string='Base Code Amount',
        digits='Account',
    )
    tax_amount = fields.Float(
        string='Tax Code Amount',
        digits='Account',
    )
    company_id = fields.Many2one(
        string='Company',
        related='payment_order_id.company_id',
        store=True,
        readonly=True,
    )
    partner_id = fields.Many2one(
        comodel_name='res.partner',
        string='Partner',
        required=False,
    )
    vat = fields.Char(
        string='CIF/NIF',
        related='partner_id.vat',
        readonly=True,
    )
    certificate_no = fields.Char(
        string='Certificate No.',
        size=32,
    )
    state_id = fields.Many2one(
        comodel_name='res.country.state',
        string="State/Province",
    )
    move_line_ids = fields.Many2many(
        comodel_name='account.move.line',
        relation='retention_line_move_line_rel',
        column1='retention_line_id',
        column2='move_line_id',
        string='Move Lines',
    )
    invoice_id = fields.Many2one(comodel_name='account.move', string='Invoice')
    invoice_ref = fields.Char(string='Invoice Reference', size=64)
    taxapp_id = fields.Many2one(
        comodel_name='retention.tax.application', string='Tax Application'
    )
    reg_code = fields.Integer('Reg. Code', group_operator=None)
    date_applied = fields.Date(
        'Date Applied',
        help="This is the date of the real application of the retention",
    )
    manual = fields.Boolean('Manual', default=True)
    excluded_percent = fields.Float('Percentage of exclusion')
    exclusion_date_certificate = fields.Date(
        string='Exclusion General Resolution Date'
    )
    unlinkable = fields.Boolean('Unlinkable', default=True)
    retention_move_line_ids = fields.One2many(
        comodel_name='retention.move.line',
        inverse_name='payment_order_line_id',
        string='Retention move lines',
        default=lambda self: self.default_retention_move_lines(),
        readonly=True,
    )
    retention_move_lines_total = fields.Float(
        string='Total',
        digits='Account',
        compute='_compute_total_retention_move_lines',
    )
    require_concept = fields.Boolean(
        default=lambda self: bool(
            self.env['ir.config_parameter']
            .sudo()
            .get_param('l10n_ar_eynes.require_retention_concept')
        )
    )
    concept_id = fields.Many2one(
        comodel_name='retention.concept',
        string='Concept',
        compute='_compute_concept_id',
        readonly=False,
        store=True,
    )
    concept_amount = fields.Float(
        string='Amount',
        digits='Account',
        related='taxapp_id.tax_allowance',
    )
    percent_applied = fields.Float(
        string='Applied percent',
        digits='Account',
        help="Aliquot used by the calculation. It can come from the partner "
        + "padron instead of the Retention Application configuration.",
    )
    applied_aliquot = fields.Float(
        string='Aliquot applied',
        digits='Account',
        compute='_compute_applied_aliquot',
    )
    total_month_retention = fields.Float(
        string='Total month retention',
        compute='_compute_total_month_retention',
        store=False,
    )
    month_applied_retentions = fields.Float(
        string='Applied retentions this month',
        compute='_compute_month_applied_retentions',
        store=False,
    )
    actual_payment_retention = fields.Float(
        string='Retention to be made in actual payment',
        compute='_compute_actual_payment_retention',
        store=False,
    )

    @api.constrains('amount')
    def _check_amount_not_zero(self):
        for rec in self:
            if float_is_zero(
                rec.amount, precision_rounding=rec.currency_id.rounding
            ):
                raise ValidationError(_("Retention Amount can't be zero"))

    @api.depends('taxapp_id')
    def _compute_concept_id(self):
        for rec in self:
            concept_id = rec.concept_id
            if rec.taxapp_id:
                concept_id = rec.taxapp_id.concept_id
            rec.concept_id = concept_id

    @api.depends('payment_order_id')
    def _compute_retention_id_domain(self):
        for line in self:
            domain = [
                ('tax_group_id.group_type', '=', 'retention'),
                ('company_id', '=', self.env.company.id),
            ]
            if line.payment_order_id:
                if line.payment_order_id.type in ('purchase', 'payment'):
                    domain.append(('type_tax_use', '=', 'purchase'))
                else:
                    domain.append(('type_tax_use', '=', 'sale'))
            line.retention_id_domain = domain

    @api.model_create_multi
    def create(self, vals):
        res = super().create(vals)
        for ret in res:
            ret.default_retention_move_lines()
        return res

    def create_retention_lines(self):
        """This method creates the retention move lines and return the ID's"""
        move_line_ids = []

        payment_orders = self.get_current_month_moves()
        retention_line = self.env[
            'account.payment.order.retention.line'
        ].search(
            [
                ('payment_order_id', 'in', payment_orders.ids),
                ('concept_id', '=', self.concept_id.id),
            ]
        )
        retention_move_lines = self.env['retention.move.line']
        if retention_line:
            retention_move_lines = retention_move_lines.search(
                [('payment_order_line_id', 'in', retention_line.ids)]
            )
            for rml in retention_move_lines:
                # [T14555] En NC el neto debe restar de la base acumulada de
                # Ganancias; si viene positivo se le invierte el signo.
                total_without_vat = rml.total_without_vat
                if (
                    rml.move_id.move_type in ('in_refund', 'out_refund')
                    and total_without_vat > 0
                ):
                    total_without_vat *= -1
                move_line_ids.append(
                    self.env['retention.move.line'].create(
                        {
                            'payment_order_line_id': self.id,
                            'move_id': rml.move_id.id,
                            'move_type': rml.move_type,
                            'total_without_vat': total_without_vat,
                            # La linea de origen se creo con la OP en borrador,
                            # asi que puede no tener referencia: la tomamos de
                            # la OP a la que pertenece, que ya esta posteada
                            'payment_order_reference': rml.payment_order_reference
                            or rml.payment_order_line_id.payment_order_id.number
                            or '',
                        }
                    )
                )

        po_lines = self.payment_order_id.line_ids.filtered(
            lambda debtline: debtline.amount > 0
        )
        for line in po_lines:
            match_concept = line.invoice_id.invoice_line_ids.filtered(
                lambda line: line.account_id in self.concept_id.account_ids
            )
            if match_concept:
                move_type_map = {
                    'in_invoice': 'In Invoice',
                    'out_invoice': 'Out Invoice',
                    'in_refund': 'In Refund',
                    'out_refund': 'Out Refund',
                }
                invoice = line.invoice_id
                if not invoice.is_multi_currency:
                    total_without_vat = (
                        line.amount
                        / invoice.amount_total
                        * invoice.amount_untaxed
                    )
                else:
                    total_without_vat = (
                        (line.amount / line.payment_order_id.payment_rate)
                        / invoice.amount_total
                        * (
                            invoice.amount_untaxed
                            * line.payment_order_id.payment_rate
                        )
                    )
                # Las NC imputadas al pago restan de la base del mes
                if line.type == 'income':
                    total_without_vat *= -1
                move_line_ids.append(
                    self.env['retention.move.line'].create(
                        {
                            'payment_order_line_id': self.id,
                            'move_id': invoice.id,
                            'move_type': move_type_map.get(
                                invoice.move_type, 'Countable balance'
                            ),
                            'total_without_vat': total_without_vat,
                            'payment_order_reference': self.payment_order_id.number
                            or '',
                        }
                    )
                )
        if move_line_ids:
            return [rec.id for rec in move_line_ids]
        return move_line_ids

    def get_current_month_moves(self):
        return self.env['account.payment.order'].search(
            [
                ('state', '=', 'posted'),
                ('partner_id', '=', self.payment_order_id.partner_id.id),
                ('date', '>=', self.date.replace(day=1)),
                (
                    'date',
                    '<=',
                    self.date.replace(day=1) + relativedelta(day=31),
                ),
            ],
            order='date desc',
            limit=1,
        )

    @api.depends('retention_move_line_ids')
    def _compute_total_retention_move_lines(self):
        for rec in self:
            rec.retention_move_lines_total = sum(
                rec.retention_move_line_ids.mapped('total_without_vat')
            )

    @api.depends('percent_applied', 'taxapp_id')
    def _compute_applied_aliquot(self):
        for rec in self:
            # Las lineas manuales y las anteriores a que se guarde la
            # alicuota aplicada caen a la configurada en la aplicacion
            rec.applied_aliquot = rec.percent_applied or rec.taxapp_id.percent

    def _get_taxable_month_total(self, total):
        """Base mensual a la que se le aplica la alicuota

        El minimo no imponible se detrae solo si la aplicacion de la
        retencion esta configurada para excluirlo, igual que en el
        calculo real de la retencion.
        """
        self.ensure_one()
        allowance = self.concept_amount
        if total <= allowance:
            return 0.0
        if self.taxapp_id.exclude_tax_allowance:
            return total - allowance
        return total

    @api.depends(
        'retention_move_lines_total',
        'concept_amount',
        'applied_aliquot',
        'taxapp_id.exclude_tax_allowance',
    )
    def _compute_total_month_retention(self):
        for rec in self:
            base = rec._get_taxable_month_total(rec.retention_move_lines_total)
            rec.total_month_retention = base * (rec.applied_aliquot / 100)

    def _get_previous_payments_move_lines(self):
        """Lineas del mes que corresponden a pagos anteriores

        No alcanza con la referencia de la OP porque las lineas del propio
        pago se crean con la OP en borrador, cuando todavia no tiene numero.
        Asi que tambien las identificamos por las facturas que se estan
        pagando en esta OP.
        """
        self.ensure_one()
        own_invoices = self.payment_order_id.line_ids.filtered(
            lambda pol: pol.amount > 0
        ).mapped('invoice_id')
        number = self.payment_order_id.number
        return self.retention_move_line_ids.filtered(
            lambda rtml: rtml.move_id not in own_invoices
            or (
                rtml.payment_order_reference
                and rtml.payment_order_reference != number
            )
        )

    @api.depends(
        'retention_move_line_ids',
        'applied_aliquot',
        'concept_amount',
        'taxapp_id.exclude_tax_allowance',
        'payment_order_id.line_ids.invoice_id',
    )
    def _compute_month_applied_retentions(self):
        for rec in self:
            previous = rec._get_previous_payments_move_lines()
            base = rec._get_taxable_month_total(
                sum(previous.mapped('total_without_vat'))
            )
            rec.month_applied_retentions = base * (rec.applied_aliquot / 100)

    @api.depends('total_month_retention', 'month_applied_retentions')
    def _compute_actual_payment_retention(self):
        for rec in self:
            rec.actual_payment_retention = (
                rec.total_month_retention - rec.month_applied_retentions
            )

    @api.depends('amount', 'currency_rate')
    def _compute_amount_currency(self):
        for rec in self:
            rec.amount_currency = rec.amount / rec.currency_rate

    @api.depends('base', 'currency_rate')
    def _compute_base_currency(self):
        for rec in self:
            rec.base_currency = rec.base / rec.currency_rate

    @api.onchange('retention_id')
    def onchange_retention_id(self):
        res = {}
        if self.retention_id:
            self.account_id = self.retention_id.get_retention_account()
            self.name = self.retention_id.name
            res['domain'] = {
                'concept_id': [('type', '=', self.retention_id.retention_type)],
            }
        return res

    def is_profit_retention(self):
        return self.retention_type == 'profit'

    def create_voucher_move_line(self):
        voucher = self.payment_order_id
        self.ensure_one()
        retention = self

        if retention.amount == 0.0:
            return {}

        # Check if the date is already setted
        # if not set the date of the voucher
        retention_vals = {}
        if not retention.date:
            retention_vals['date'] = voucher.date
        retention.write(retention_vals)

        balance = retention.amount
        amount_currency = balance
        if voucher.is_multi_currency:
            amount_currency = retention.amount_currency
        if voucher.type in ('purchase', 'payment'):
            balance = -balance
            amount_currency = -amount_currency

        if voucher.type == 'payment':
            self.apply_retention_sequence()

        # Create the move line of the retetention
        move_line = {
            'date': voucher.date,
            'date_maturity': voucher.date_due,
            'name': retention.name or '/',
            'account_id': retention.account_id.id,
            'tax_line_id': retention.retention_id.id,
            'journal_id': voucher.journal_id.id,
            'partner_id': voucher.partner_id.id,
            'credit': abs(balance) if balance < 0 else 0.0,
            'debit': balance if balance > 0 else 0.0,
            'amount_currency': amount_currency,
            'currency_id': self.currency_id.id,
        }

        return move_line

    def apply_retention_sequence(self):
        retention_journal = self.env['account.journal'].search(
            [('tax_id', '=', self.retention_id.id)]
        )
        if not retention_journal.sequence_id.id:
            raise ValidationError(
                _(
                    "This journal '%s' does not have a sequence.\n"
                    "To add one, go to the journal and create a sequence"
                )
                % self.retention_id.name
            )
        if not self.certificate_no:
            number = retention_journal.sequence_id._next()
            self.write({'certificate_no': number})

    @api.model
    def get_readeable_name(self):
        """
        Returns an easy name used for exporters to print error messages
        """
        rl_id = self.id
        rl_name = self.name
        rl_partner_name = self.partner_id.name or 'Undefined'
        name = "RTL(#{})[{}-{}]".format(rl_id, rl_name, rl_partner_name)
        return name

    def unlink(self):
        """
        Unlink retention lines restrictions was moved to api.ondelete method
        """
        return super().unlink()

    @api.ondelete(at_uninstall=False)
    def _check_retention_unlink(self):
        non_unlinkable = self.filtered(lambda rec: not rec.unlinkable)
        if non_unlinkable:
            raise UserError(
                _("You can't delete a retention of a Posted Payment Order")
            )

    def write_defaults(self, retention_vals, disable_retentions):
        for rec in self:
            write_vals = {'unlinkable': retention_vals['unlinkable']}
            prec = self.env['decimal.precision'].precision_get('Account')
            if float_is_zero(rec.base, precision_digits=prec):
                write_vals.update({'base': retention_vals['base']})
            if float_is_zero(rec.base_amount, precision_digits=prec):
                write_vals.update({'base_amount': retention_vals['base']})
            if write_vals.get('base', False) and float_is_zero(
                write_vals['base'] - rec.amount, precision_digits=prec
            ):
                raise UserError(
                    _(
                        'You must enter a valid base amount for this retention: %s'
                    )
                    % rec.retention_id.name
                )
            rec.write(write_vals)


class RetentionMoveLine(models.Model):
    _name = 'retention.move.line'
    _description = 'Retention move lines showed in payment order'

    payment_order_line_id = fields.Many2one(
        comodel_name='account.payment.order.retention.line',
        string='Payment order',
        ondelete='cascade',
    )
    move_id = fields.Many2one(comodel_name='account.move', string='Move')
    move_type = fields.Char(string='Move type', readonly=True)
    move_name = fields.Char(
        string='Move name', readonly=True, related='move_id.name'
    )
    total_without_vat = fields.Float(string='Total without vat', readonly=True)
    payment_order_reference = fields.Char(string="Payment order", readonly=True)


class AccountPaymentOrderConceptLine(models.Model):
    _name = "account.payment.order.concept.line"
    _description = "Account Payment Order Concept Line"

    name = fields.Char(string='Description', size=128)
    journal_id = fields.Many2one(
        comodel_name='account.journal',
        string='Journal',
    )
    account_id = fields.Many2one(
        comodel_name='account.account', string='Account', required=True
    )
    payment_order_id = fields.Many2one(
        comodel_name='account.payment.order',
        string='Voucher',
    )
    amount = fields.Float(
        string='Amount',
        digits='Account',
    )
    amount_currency = fields.Float(
        string='Amount in Partner Currency',
        digits=(16, 2),
        help='Payment amount in the partner currency',
    )
    currency_id = fields.Many2one(related='payment_order_id.currency_id')
    account_analytic_id = fields.Many2one(
        comodel_name='account.analytic.account',
        string='Analytic Account',
    )

    def _get_amount_currency(self):
        """Importe en la moneda del comprobante. Si la línea se creó solo con el
        importe en pesos (p. ej. desde otro módulo) se convierte con la
        cotización del comprobante."""
        self.ensure_one()
        order = self.payment_order_id
        if not order.is_multi_currency:
            return self.amount
        return self.amount_currency or order.currency_id.round(
            self.amount / order.payment_rate
        )

    @api.onchange('amount')
    def onchange_amount(self):
        order = self.payment_order_id
        if order.is_multi_currency and order.payment_rate:
            self.amount_currency = self.amount / order.payment_rate
        else:
            self.amount_currency = self.amount

    @api.onchange('amount_currency')
    def onchange_amount_currency(self):
        order = self.payment_order_id
        if order.is_multi_currency:
            self.amount = self.amount_currency * order.payment_rate

    @api.onchange('journal_id')
    def change_journal_id(self):
        if self.journal_id:
            self.account_id = self.journal_id.suspense_account_id.id

    @api.onchange('account_id')
    def change_account_id(self):
        if self.account_id:
            journal_ids = self.env['account.journal'].search(
                [('suspense_account_id', '=', self.account_id.id)]
            )
            self.journal_id = journal_ids and journal_ids[0] or False


class AccountPaymentOrderIssuedCheckLine(models.Model):
    _name = 'account.payment.order.issued.check.line'
    _description = 'Model to communicate issued checks with payment orders'

    payment_order_id = fields.Many2one(comodel_name='account.payment.order')
    journal_id = fields.Many2one(
        comodel_name='account.journal',
        string='journal',
        domain=[('type', '=', 'bank')],
    )
    checkbook_id = fields.Many2one(
        comodel_name='account.payment.method.line',
        string='Checkbook',
        required=True,
    )
    issued_check_id = fields.Many2one(
        comodel_name='account.check',
        string='Check',
        required=True,
    )
    echeq_without_number = fields.Boolean(
        related='checkbook_id.echeq_without_number'
    )
    bank_id = fields.Many2one(
        comodel_name='res.bank',
        related='issued_check_id.bank_id',
        string='Bank',
    )
    type = fields.Selection(related='issued_check_id.type', string='Type')
    checkbook_format = fields.Selection(
        related='issued_check_id.checkbook_format', string='Format'
    )
    amount = fields.Float(string='Amount', required=True)
    issue_date = fields.Date(string='Issue Date')
    payment_date = fields.Date(
        string='Payment Date',
        help="Only if this check is post dated",
    )
    clearing = fields.Selection(
        selection=[('24', '24 hs'), ('48', '48 hs'), ('72', '72 hs')],
        string='Clearing',
        default='24',
    )
    origin = fields.Char(string='Origin', size=64)
    signatory = fields.Char(string='Signatory', size=64)
    crossed = fields.Boolean(string='Crossed')
    not_order = fields.Boolean(string='Not Order')
    amount_currency = fields.Float(
        related='issued_check_id.amount_currency',
        string='Amount Currency',
    )

    @api.onchange('checkbook_id')
    def _onchange_checkbook_id(self):
        if not self.checkbook_id:
            return
        self.checkbook_format = self.checkbook_id.format
        self.type = self.checkbook_id.type

    @api.onchange('issue_date')
    def _onchange_issue_date(self):
        if not self.issue_date:
            return
        if self.type == 'common':
            self.payment_date = self.issue_date

    @api.model_create_multi
    def create(self, vals):
        res = super().create(vals)
        for line in res:
            line.issued_check_id.write(self.prepare_line_vals(line))
        return res

    def write(self, vals):
        if vals.get('issued_check_id'):
            self.issued_check_id.write(self.clear_check_vals())
        res = super().write(vals)
        self.issued_check_id.write(self.prepare_line_vals())
        return res

    def unlink(self):
        """
        Unlink restrictions was moved to api.ondelete method
        """
        for line in self:
            line.issued_check_id.write(self.clear_check_vals())
        return super().unlink()

    @api.ondelete(at_uninstall=False)
    def _check_issued_check_unlink(self):
        non_draft_checks = self.filtered(
            lambda line: line.issued_check_id.issued_check_state != 'draft'
        )
        if non_draft_checks:
            raise ValidationError(
                _("You are trying to delete a check that is not in draft")
            )

    def prepare_line_vals(self, line=False):
        line = line or self
        return {
            'payment_order_id': line.payment_order_id.id,
            'amount': line.amount,
            'issue_date': line.issue_date,
            'payment_date': line.payment_date,
            'clearing': line.clearing,
            'origin': line.origin,
            'signatory': line.signatory,
            'crossed': line.crossed,
            'not_order': line.not_order,
        }

    def clear_check_vals(self):
        return {
            'payment_order_id': False,
            'amount': False,
            'issue_date': False,
            'payment_date': False,
            'clearing': False,
            'origin': False,
            'signatory': False,
            'crossed': False,
            'not_order': False,
        }
