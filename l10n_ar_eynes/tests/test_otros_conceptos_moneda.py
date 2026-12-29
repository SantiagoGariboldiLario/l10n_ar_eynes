from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestOtrosConceptosMoneda(TransactionCase):
    """Otros Cobros / Otros Pagos en USD: importe en moneda de Otros Conceptos."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.usd = cls.env.ref("base.USD")
        cls.usd.active = True
        cls.env.user.group_ids += cls.env.ref("base.group_multi_currency")
        cls.company = cls.env["res.company"].search(
            [("currency_id.name", "=", "ARS"), ("chart_template", "!=", False)],
            limit=1,
        )
        if not cls.company:
            cls.skipTest(cls, "Sin compañía en pesos con plan de cuentas")
        cls.env = cls.env(
            context=dict(cls.env.context, allowed_company_ids=cls.company.ids)
        )
        cls.partner = cls.env["res.partner"].create({"name": "Otros cobros USD"})
        cls.cuenta, puente = cls.env["account.account"].create(
            [
                {
                    "name": f"Prueba {codigo}",
                    "code": codigo,
                    "account_type": tipo,
                    "company_ids": [(6, 0, cls.company.ids)],
                }
                for codigo, tipo in (
                    ("ZZ001", "income_other"),
                    ("ZZ002", "asset_current"),
                )
            ]
        )
        cls.banco = cls.env["account.journal"].create(
            {
                "name": "Banco de prueba",
                "code": "ZBAN",
                "type": "bank",
                "company_id": cls.company.id,
                "suspense_account_id": puente.id,
            }
        )
        Journal = cls.env["account.journal"]
        cls.diarios = {}
        for tipo in ("receipt", "payment"):
            for moneda in (cls.usd, cls.company.currency_id):
                cls.diarios[tipo, moneda] = Journal.create(
                    {
                        "name": f"Prueba {tipo} {moneda.name}",
                        "code": f"Z{tipo[0]}{moneda.name}"[:5],
                        "type": tipo,
                        "due_date": "2020-01-01",
                        "currency_id": moneda.id,
                        "company_id": cls.company.id,
                        "sequence_id": cls.env["ir.sequence"]
                        .create({"name": "Prueba", "prefix": f"Z{tipo}{moneda.name}"})
                        .id,
                    }
                )

    def _form(self, tipo="receipt", moneda=None):
        form = Form(
            self.env["account.payment.order"].with_context(
                default_type=tipo, type=tipo, default_other_payment=True
            ),
            "l10n_ar_eynes.other_payment_view_form",
        )
        form.partner_id = self.partner
        form.journal_id = self.diarios[tipo, moneda or self.usd]
        return form

    def _cargar(self, form, campo, *importes):
        with form.payment_mode_line_ids.new() as line:
            line.payment_mode_id = self.banco
            setattr(line, campo, sum(importes))
        for importe in importes:
            with form.concept_line_ids.new() as line:
                line.name = "Concepto"
                line.account_id = self.cuenta
                setattr(line, campo, importe)

    def _validar(self, form):
        order = form.save()
        res = order.proforma_voucher()
        self.assertEqual(order.state, "posted", res)
        self.assertFalse(order.writeoff_amount)
        conceptos = order.move_id.line_ids.filtered(
            lambda x: x.account_id == self.cuenta
        )
        return order, conceptos

    def test_cobro_cargado_en_usd(self):
        form = self._form()
        form.payment_rate = 1655.0
        self._cargar(form, "amount_currency", 1500.0)
        order, conceptos = self._validar(form)
        self.assertEqual(order.concept_line_ids.amount, 2482500.0)
        self.assertEqual(conceptos.currency_id, self.usd)
        self.assertEqual(conceptos.credit, 2482500.0)
        self.assertEqual(conceptos.amount_currency, -1500.0)
        self.assertEqual(sum(order.move_id.line_ids.mapped("amount_currency")), 0.0)

    def test_cobro_cargado_en_pesos(self):
        form = self._form()
        form.payment_rate = 1655.0
        self._cargar(form, "amount", 1655000.0, 827500.0)
        order, conceptos = self._validar(form)
        self.assertEqual(
            order.concept_line_ids.mapped("amount_currency"), [1000.0, 500.0]
        )
        self.assertEqual(sum(conceptos.mapped("amount_currency")), -1500.0)

    def test_pago_cargado_en_usd(self):
        form = self._form("payment")
        form.payment_rate = 1655.0
        self._cargar(form, "amount_currency", 1500.0)
        _order, conceptos = self._validar(form)
        self.assertEqual(conceptos.debit, 2482500.0)
        self.assertEqual(conceptos.amount_currency, 1500.0)

    def test_cambio_de_cotizacion(self):
        """Cobros mantienen los pesos y pagos los dólares, como los métodos de pago."""
        for tipo, pesos, dolares in (
            ("receipt", 1500000.0, 1000.0),
            ("payment", 2250000.0, 1500.0),
        ):
            form = self._form(tipo)
            form.payment_rate = 1000.0
            self._cargar(form, "amount_currency", 1500.0)
            form.payment_rate = 1500.0
            order, conceptos = self._validar(form)
            for lineas in (order.payment_mode_line_ids, order.concept_line_ids):
                self.assertEqual(lineas.amount, pesos)
                self.assertEqual(lineas.amount_currency, dolares)
            self.assertEqual(abs(conceptos.amount_currency), dolares)

    def test_linea_creada_solo_en_pesos(self):
        """Otros módulos crean la línea sin el importe en moneda."""
        form = self._form()
        form.payment_rate = 1655.0
        self._cargar(form, "amount_currency", 1500.0)
        order = form.save()
        order.concept_line_ids.amount_currency = 0.0
        res = order.proforma_voucher()
        self.assertEqual(order.state, "posted", res)
        concepto = order.move_id.line_ids.filtered(
            lambda x: x.account_id == self.cuenta
        )
        self.assertEqual(concepto.amount_currency, -1500.0)

    def test_cobro_en_pesos(self):
        form = self._form(moneda=self.company.currency_id)
        self._cargar(form, "amount", 1000.0)
        _order, conceptos = self._validar(form)
        self.assertEqual(conceptos.credit, 1000.0)
        self.assertEqual(conceptos.amount_currency, -1000.0)
