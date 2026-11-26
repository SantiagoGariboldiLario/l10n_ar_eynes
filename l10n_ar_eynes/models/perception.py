##############################################################################
#   Copyright (c) 2018 Eynes/E-MIPS (www.eynes.com.ar)
#   License AGPL-3.0 or later (http://www.gnu.org/licenses/agpl.html).
##############################################################################

import logging

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.tools import float_is_zero

_logger = logging.getLogger(__name__)


class PerceptionTaxLine(models.Model):
    _name = "perception.tax.line"
    _description = "Perception Tax Line"

    name = fields.Char(
        string='Perception',
        required=True,
        size=64,
        compute='_compute_name',
        store=True,
        readonly=False,
        copy=True,
    )
    date = fields.Date(index=True)
    invoice_id = fields.Many2one(
        'account.move', string='Invoice', ondelete='cascade'
    )
    base = fields.Float(digits='Account', required=True)
    amount = fields.Float(digits='Account', required=True)
    base_secondary_currency = fields.Float(
        string='Base in secondary currency',
        digits='Account',
        compute='_compute_base_amount_second_cur',
    )
    amount_secondary_currency = fields.Float(
        string='Amount in secondary currency',
        digits='Account',
        compute='_compute_base_amount_second_cur',
    )
    perception_id_domain = fields.Binary(
        compute='_compute_perception_id_domain'
    )
    perception_id = fields.Many2one(
        'account.tax',
        string='Perception Tax',
        required=True,
        help="Perception configuration used for this perception tax, "
        "where all the configuration resides. Accounts, Tax Codes, etc.",
    )
    company_id = fields.Many2one(
        comodel_name="res.company",
        default=lambda self: self._default_company_id(),
        readonly=True,
        required=True,
        store=True,
    )
    partner_id = fields.Many2one(
        'res.partner',
        string='Partner',
        required=True,
    )
    vat = fields.Char(
        related='partner_id.vat',
        string='CIF/NIF',
        readonly=True,
    )
    state_id = fields.Many2one(
        'res.country.state',
        string="State/Province",
        compute='_compute_state_id',
        store=True,
        readonly=False,
    )
    aml_id = fields.Many2one(
        'account.move.line',
        string='Invoice Tax',
        ondelete='cascade',
    )
    manual = fields.Boolean(default=True)
    reg_code = fields.Integer('Reg. Code')
    tax_app_id = fields.Many2one(
        'perception.tax.application', 'Tax Application'
    )
    concept_id = fields.Many2one('perception.concept', string='Concept')
    require_concept = fields.Boolean(
        default=lambda self: bool(
            self.env['ir.config_parameter']
            .sudo()
            .get_param('l10n_ar_eynes.require_perception_concept')
        )
    )
    percent = fields.Float(
        string='Alícuota',
        digits='Account',
        help="Effective alícuota applied (percent × (1 − excluded_percent)). "
        "Used to compute the company-currency amount without rounding drift.",
    )

    @api.constrains('base')
    def _check_base_not_zero(self):
        for rec in self:
            if float_is_zero(
                rec.base, precision_rounding=rec.invoice_id.currency_id.rounding
            ):
                raise ValidationError(_("Perception Base can't be zero"))

    @api.constrains('amount')
    def _check_amount_not_zero(self):
        for rec in self:
            if float_is_zero(
                rec.amount,
                precision_rounding=rec.invoice_id.currency_id.rounding,
            ):
                raise ValidationError(_("Perception Amount can't be zero"))

    def _default_company_id(self):
        return self.env.company.id

    @api.depends('perception_id')
    def _compute_name(self):
        for rec in self:
            rec.name = '' if not rec.perception_id else rec.perception_id.name

    @api.depends('perception_id')
    def _compute_state_id(self):
        for rec in self:
            rec.state_id = rec.perception_id.state_id

    @api.depends('invoice_id')
    def _compute_perception_id_domain(self):
        for rec in self:
            domain = [
                ('tax_group_id.group_type', '=', 'perception'),
                ('company_id', '=', rec.env.company.id),
            ]
            if rec.invoice_id:
                if rec.invoice_id.move_type.startswith('in_'):
                    domain.append(('type_tax_use', '=', 'purchase'))
                else:
                    domain.append(('type_tax_use', '=', 'sale'))
            rec.perception_id_domain = domain

    @api.depends(
        'base',
        'amount',
        'percent',
        'invoice_id.is_multi_currency',
        'invoice_id.currency_id',
        'invoice_id.company_currency_id',
        'invoice_id.currency_rate',
        'invoice_id.secondary_currency_rate',
    )
    def _compute_base_amount_second_cur(self):
        for rec in self:
            rec.base_secondary_currency = 0
            rec.amount_secondary_currency = 0
            if rec.invoice_id.is_multi_currency:
                if (
                    rec.invoice_id.company_currency_id
                    != rec.invoice_id.currency_id
                ):
                    currency_rate = rec.invoice_id.currency_rate
                elif rec.invoice_id.secondary_currency_rate:
                    currency_rate = 1 / rec.invoice_id.secondary_currency_rate
                else:
                    continue
                base_company = round(rec.base * currency_rate, 2)
                rec.base_secondary_currency = base_company
                if rec.percent:
                    if rec.base and base_company:
                        rec.amount_secondary_currency = round(
                            base_company * rec.percent / 100, 2
                        )
                else:
                    # percent no se completa para percepciones manuales (p. ej.
                    # despachos de importación) ni para las generadas por
                    # código python según posición fiscal (ver account_move.py
                    # _automatic_perception_calculation). El importe en moneda
                    # del comprobante es el dato de origen: derivar la alícuota
                    # de amount/base y redondearla generaba diferencias de
                    # miles de pesos (port de 17.0 T16945).
                    rec.amount_secondary_currency = round(
                        rec.amount * currency_rate, 2
                    )

    def autocomplete_base_amount(self, amount_untaxed):
        for rec in self:
            if rec._origin.base == rec.base:
                # Autocompletamos el importe de la base imponible en el caso de que el
                # usuario no haya ingresado el importe a mano
                rec.base = amount_untaxed

    @api.model
    def get_readeable_name(self):
        """
        Returns an easy name used for exporters to print error messages
        """
        ptl_id = self.id
        ptl_name = self.name
        ptl_partner_name = self.partner_id.name or 'Undefined'
        name = "RTL(#{})[{}-{}]".format(ptl_id, ptl_name, ptl_partner_name)
        return name


class PerceptionVatTax(models.Model):
    _name = "perception.vat.tax"
    _description = "VAT Taxes for Perception Calculation"
    _rec_name = 'tax_id'

    tax_id = fields.Many2one('account.tax', 'VAT Tax', required=True)
    application_id = fields.Many2one(
        'perception.tax.application',
        'Perception Tax Application',
        required=True,
    )
    rate = fields.Float(
        'Rate',
        help="Rate from 1.0 to 0.0. This is the proportion of percent "
        "applied to base amount of this tax.",
    )


class PerceptionConcept(models.Model):
    _name = "perception.concept"
    _description = "Perception Concepts"

    name = fields.Char('Description', size=256, required=True)
    code = fields.Char('Code', size=32)
    type = fields.Selection(
        [
            ('vat', 'VAT'),
            ('gross_income', 'Gross Income'),
            ('profit', 'Profit'),
            ('other', 'Other'),
        ],
        'Type',
        required=True,
    )
    no_subject = fields.Boolean(
        'No Subject',
        help="Check this if Perception should not "
        "be applied for this Concept",
    )
    account_ids = fields.Many2many(
        'account.account',
        'account_perception_concept_rel',
        'concept_id',
        'account_id',
        'Accounts',
    )
    notes = fields.Text('Notes')
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        default=lambda self: self._get_company(),
        readonly=True,
    )

    @api.model
    def _get_company(self):
        return self.env.company


class PerceptionActivity(models.Model):
    _name = "perception.activity"
    _description = "Perception Gross Income Activity"

    name = fields.Char('Description', size=256, required=True)
    code = fields.Char('Code', size=32)
    type = fields.Selection(
        [
            ('vat', 'VAT'),
            ('gross_income', 'Gross Income'),
            ('profit', 'Profit'),
            ('other', 'Other'),
        ],
        'Type',
        required=True,
    )
    notes = fields.Text('Notes')
    company_id = fields.Many2one(
        comodel_name='res.company',
        string='Company',
        default=lambda self: self._get_company(),
        readonly=True,
    )

    @api.model
    def _get_company(self):
        return self.env.company


class PerceptionTaxApplication(models.Model):
    _name = "perception.tax.application"

    name = fields.Char('Description', size=128)
    reg_code = fields.Integer('Reg. Code')
    concept_id_domain = fields.Binary(
        string='Concept filter ', compute='_compute_concept_domain'
    )
    concept_id = fields.Many2one('perception.concept')
    activity_id_domain = fields.Binary(
        string='Activity filter ', compute='_compute_activity_domain'
    )
    activity_id = fields.Many2one('perception.activity')
    perception_tax_id = fields.Many2one(comodel_name='account.tax')
    # Minimo No Imponible
    tax_allowance = fields.Float(
        'Tax Allowance',
        digits='Account',
        help="Perception will be calculated over this amount.",
    )
    exclude_tax_allowance = fields.Boolean(
        'Exclude Tax Allowance',
        default=False,
        help="Check this if Tax Allowance should be excluded from "
        "calculated Base",
    )
    calculation_base = fields.Selection(
        [
            ('amount_taxed', 'Invoice Net Taxed'),
            ('amount_no_taxed', 'Invoice Net Untaxed'),
            ('amount_total', 'Invoice Total'),
            ('amount_untaxed', 'Invoice Subtotal'),
            ('proportional_vat', 'Rate Proportional VAT'),
            # Alicuota proporcional al IVA
        ],
        'Calculation Base',
        required=True,
    )
    vat_tax_ids = fields.One2many(
        'perception.vat.tax', 'application_id', 'VAT Taxes for Calculation'
    )
    # Monto Minimo
    tax_minimum = fields.Float(
        'Tax Minimum',
        digits='Account',
        help="Perception is performed when the amount thereof "
        "exceeds this value.",
    )
    percent = fields.Float(
        'Percent',
        digits='Account',
        help="Percent to Apply if the Partner is inscripted in the Tax",
    )
    sit_iibb = fields.Many2one(
        comodel_name='iibb.situation', string='Situation of IIBB'
    )

    _concept_activity_uniq = models.Constraint(
        'UNIQUE (concept_id, activity_id, perception_tax_id)',
        'The tuple of Concept, Activity must be unique per Perception !',
    )

    @api.depends('perception_tax_id')
    def _compute_concept_domain(self):
        for rec in self:
            if rec.perception_tax_id:
                rec.concept_id_domain = [
                    ('type', '=', rec.perception_tax_id.retention_type)
                ]
            else:
                rec.concept_id_domain = [()]

    @api.depends('perception_tax_id')
    def _compute_activity_domain(self):
        for rec in self:
            if rec.perception_tax_id:
                rec.activity_id_domain = [
                    ('type', '=', rec.perception_tax_id.retention_type)
                ]
            else:
                rec.activity_id_domain = [()]

    # @api.model
    # def _compute_proportional_vat(
    #     self, percent, line_vals, tax_application=False
    # ):
    #     vat_tax = {}
    #     base = 0.0
    #     tax_application = tax_application or self
    #     for t in tax_application.vat_tax_ids:
    #         vat_tax[t.tax_id.id] = t.rate

    #     if line_vals.get('vat_taxes'):
    #         for tax_id, vals in line_vals['vat_taxes'].items():
    #             if tax_id in vat_tax:
    #                 base += vals['base_amount'] * vat_tax[tax_id]

    #     amount = round(base * (percent / 100.0), 2)
    #     return amount

    def check_applicable(
        self,
        destination_shipping,
        source_shipping,
        sit_iibb=False,
        from_padron=False,
        excluded_percent=0.0,
    ):
        """
        Este método es utilizado para determinar si una percepción debe ser aplicada al cliente
        según su configuración.
        """
        self.ensure_one()

        if not self.perception_tax_id.active:
            return False

        if excluded_percent == 1.0:
            return False

        if not self.perception_tax_id.state_id:
            return True

        if self.perception_tax_id.applicable_state == 'always':
            return True

        if self.perception_tax_id.always_apply_padron and from_padron:
            return True

        # Chequeamos la situacion de IIBB, si es CM,
        # directamente retornamos True
        if self.perception_tax_id.check_sit_iibb:
            _logger.info("Chequeo de situacion IIBB activado")
            multilateral = self.env.ref(
                "l10n_ar_eynes.iibb_situation_multilateral"
            )
            if sit_iibb == multilateral:
                _logger.info(
                    "Partner es Convenio Multilateral, "
                    f"aplica Retencion {self.name}"
                )
                return True

        partner_state = False
        retention_state = self.perception_tax_id.state_id.id
        destination_shipping = self.env['res.partner'].browse(
            destination_shipping.address_get(['delivery']).get('delivery')
        )
        if self.perception_tax_id.applicable_state == 'dest':
            partner_state = destination_shipping.state_id.id
            if not partner_state:
                raise UserError(
                    _("There is no State configured for the Supplier %s")
                    % destination_shipping.name
                )
        elif self.perception_tax_id.applicable_state == 'source':
            partner_state = source_shipping.state_id.id
            if not partner_state:
                raise UserError(
                    _('There is no State configured for this Company')
                )
        # Hacemos el chequeo de los states
        return retention_state == partner_state

    def check_concept(self, account_id):
        """
        Este método es útil cuando ya sabemos que la factura lleva percepciones pero necesitamos chequear si
         un producto en particular está afectado o no.
        """
        if self.concept_id.account_ids.filtered(
            lambda account: account == account_id
        ):
            return True
        return False

    def get_perception_data(self, partner, invoice_date, tax_id=None):
        perception = self.perception_tax_id or tax_id
        # Partimos de la configuración básica de la aplicación de la percepción
        data = {
            'activity_id': self.activity_id.id,
            'excluded_percent': 0.0,
            'percent': self.percent,
            'ex_date_to': False,
            'ex_date_from': False,
            'sit_iibb': False,
            'from_padron': False,
            'coeficient': False,
        }

        # Aplicamos la modificación de alícuotas, exclusiones, etc según los datos del padrón:
        invoice_date = invoice_date or fields.Date.today()
        partner_perception_lines = partner.perception_ids.filtered(
            lambda line: line.perception_id == perception
        )
        if self.activity_id:
            partner_perception_lines.filtered(
                lambda line: not line.activity_id
                or line.activity_id == self.activity_id
            )
        partner_perception_period = partner_perception_lines.filtered(
            lambda line: not line.period
            or (
                line.period
                <= invoice_date
                <= (
                    (line.period + relativedelta(months=1))
                    - relativedelta(days=1)
                )
            )
        )
        if not partner_perception_period and partner_perception_lines:
            partner_perception_periods = partner_perception_lines.filtered(
                lambda line: not line.period or (line.period <= invoice_date)
            )
            max_period = max(partner_perception_periods.mapped('period'))
            partner_perception_period = partner_perception_periods.filtered(
                lambda line: line.period == max_period
            )
        if partner_perception_period:
            data.update(
                {
                    'excluded_percent': partner_perception_period.excluded_percent,
                    'percent': partner_perception_period.percent,
                    'ex_date_to': partner_perception_period.ex_date_to,
                    'ex_date_from': partner_perception_period.ex_date_from,
                    'sit_iibb': partner_perception_period.sit_iibb,
                    'from_padron': partner_perception_period.from_padron,
                    'coeficient': partner_perception_period.coeficient,
                }
            )

        # Si el registro del período no tiene exclusión, buscar en todos los
        # registros del partner si existe un certificado de exclusión con rango
        # de fechas que cubra la fecha de factura (puede estar en otro período).
        if data['excluded_percent'] != 1.0:
            active_exclusion = partner_perception_lines.filtered(
                lambda line: line.excluded_percent == 1.0
                and line.ex_date_from
                and line.ex_date_to
                and line.ex_date_from <= invoice_date <= line.ex_date_to
                and (not line.period or line.period <= invoice_date)
            )
            if active_exclusion:
                data['excluded_percent'] = 1.0
                data['ex_date_from'] = active_exclusion[0].ex_date_from
                data['ex_date_to'] = active_exclusion[0].ex_date_to

        return data

    def _get_base_from_account_move_lines(self, field, lines):
        return sum(lines.mapped(field))

    def _get_base_from_list(self, field, lines):
        return sum(line[field] for line in lines)

    def compute_base(self, lines, currency_rate):
        self.ensure_one()

        method_name = '_get_base_from_account_move_lines'
        if isinstance(lines, list):
            method_name = '_get_base_from_list'
        method = getattr(self, method_name)

        base = 0.0
        if self.calculation_base in ('proportional_vat', 'amount_taxed'):
            # TODO
            base = method('amount_taxed', lines)
        elif self.calculation_base == 'amount_total':
            base = method('price_total', lines)
        elif self.calculation_base == 'amount_no_taxed':
            # TODO
            base = method('amount_no_taxed', lines)
        elif self.calculation_base == 'amount_untaxed':
            base = method('price_subtotal', lines)

        # Necesitamos cambiarle el signo a la base para el caso de las NC desde POS
        sign = -1 if base < 0 else 1
        base = base * sign
        tax_allowance = (
            self.tax_allowance / currency_rate
            if self.tax_allowance > 0
            else 0.0
        )

        if base < tax_allowance:
            return 0.0

        if self.exclude_tax_allowance:
            base -= tax_allowance
        return base * sign

    def apply_perception(self, perception_data):
        percent = perception_data['percent']
        excluded_percent = perception_data['excluded_percent']
        currency_rate = perception_data.get('currency_rate', 1.0)

        base = self.compute_base(perception_data['lines'], currency_rate)
        if base == 0.0:
            return 0.0, 0.0, 0.0
        sign = -1 if base < 0 else 1
        base = base * sign
        # # TODO: Testear proportional_vat
        # if self.calculation_base == 'proportional_vat':
        #     amount = self._compute_proportional_vat(percent, vals)
        # else:
        #     amount = round(base * (percent / 100.0), 2)

        amount = base * percent / 100.0
        # Con la presentación de AGIP tuvimos problemas de redondeo. Cuando el importe a percibir
        # era xx.xx5 round() redondeaba para arriba y necesitábamos que redondee para abajo.
        # Explicación en --> https://stackoverflow.com/a/38239630
        amount = round(amount + 10 ** (-len(str(amount)) - 1), 2)

        # Chequeamos contra el minimo a percibir
        tax_minimum = (
            self.tax_minimum / currency_rate if self.tax_minimum > 0 else 0.0
        )
        if amount < tax_minimum:
            return 0.0, 0.0, 0.0

        # Si la cantidad de la percepcion es 0.0, tambien lo sera
        # la base, para que de esta manera no se aplique percepcion
        if amount == 0.0:
            base = 0.0

        # Si tenemos excluded_percent, lo aplicamos
        amount *= 1 - excluded_percent

        # Effective alícuota after exclusion, used by exporters to avoid
        # rounding drift when converting FC amounts to company currency.
        percent_effective = round(percent * (1 - excluded_percent), 2)

        return base * sign, amount * sign, percent_effective
