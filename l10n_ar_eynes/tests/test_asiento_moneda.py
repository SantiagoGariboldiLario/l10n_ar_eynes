from odoo.tests import Form, TransactionCase, tagged


@tagged("post_install", "-at_install")
class TestAsientoMoneda(TransactionCase):
    """Un asiento en moneda extranjera usa la cotización de su fecha."""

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
        Rate = cls.env["res.currency.rate"]
        Rate.search([("currency_id", "=", cls.usd.id)]).unlink()
        for fecha, valor in (("2026-01-10", 1000.0), ("2026-02-10", 1200.0)):
            Rate.create(
                {
                    "currency_id": cls.usd.id,
                    "company_id": cls.company.id,
                    "name": fecha,
                    "inverse_company_rate": valor,
                }
            )
        cls.journal = cls.env["account.journal"].search(
            [("type", "=", "general"), ("company_id", "=", cls.company.id)],
            limit=1,
        )
        cls.cuentas = cls.env["account.account"].search(
            [
                ("account_type", "=", "asset_current"),
                ("company_ids", "in", cls.company.id),
            ],
            limit=2,
        )

    def _asiento(self, fecha):
        form = Form(
            self.env["account.move"].with_context(
                default_move_type="entry", default_journal_id=self.journal.id
            )
        )
        form.date = fecha
        for cuenta, monto in zip(self.cuentas, (100, -100)):
            with form.line_ids.new() as line:
                line.account_id = cuenta
                line.currency_id = self.usd
                line.amount_currency = monto
        return form.save()

    def test_toma_la_cotizacion_de_su_fecha(self):
        move = self._asiento("2026-01-15")
        self.assertEqual(move.line_ids.mapped("debit"), [100000.0, 0.0])
        self.assertEqual(move.line_ids.mapped("credit"), [0.0, 100000.0])

    def test_cambio_de_fecha(self):
        move = self._asiento("2026-01-15")
        with Form(move) as form:
            form.date = "2026-02-15"
        self.assertEqual(move.line_ids.mapped("debit"), [120000.0, 0.0])

    def test_importe_en_pesos_a_mano(self):
        """Si se escribe otro importe en pesos, se respeta."""
        move = self._asiento("2026-01-15")
        with Form(move) as form:
            with form.line_ids.edit(0) as line:
                line.debit = 111000
            with form.line_ids.edit(1) as line:
                line.credit = 111000
        self.assertEqual(move.line_ids.mapped("debit"), [111000.0, 0.0])
        self.assertEqual(move.line_ids.mapped("amount_currency"), [100.0, -100.0])
