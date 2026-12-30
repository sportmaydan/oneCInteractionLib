"""create_supplier_order with currency / rate (the fake 1C answers the rate query from `rates`)."""
import unittest
from unittest.mock import MagicMock

from _fakes import make_conn
from oneCInteraction import ValidationError

ITEMS = [{"article": "A-1", "quantity": 2, "price": 10.0}]


def mref(s_name="r"):
    r = MagicMock()
    r.IsEmpty.return_value = False
    r.UUID.return_value = "22222222-2222-2222-2222-222222222222"
    r.__str__ = lambda self: s_name
    return r


def conn(rates=None, read_only=True):
    def rows(text, params):
        if "КурсыВалют" in text:
            return rates if rates is not None else []
        return [{"Qty": 0.0}]
    c = make_conn(rows, read_only=read_only)
    c.s_organisation_code = "org"
    c.c_v8.found("Контрагенты", "Склады", "Организации", "Валюты", "Номенклатура")
    c.c_v8.Catalogs.Контрагенты.FindByCode.return_value.ОсновнойДоговорКонтрагента.IsEmpty.return_value = False
    c.documents.c_connection.first_ref = lambda t, p=None: mref(p["N"] if p and "N" in p and "Валюты" in t else "nom")
    return c


class CurrencyTestCase(unittest.TestCase):
    def test_no_currency_works_as_before(self):
        c = conn(read_only=False)
        r = c.documents.create_supplier_order("1", "1", ITEMS)
        doc = c.c_v8.Documents.ЗаказПоставщику.CreateDocument.return_value
        self.assertEqual((doc.КурсВзаиморасчетов, doc.КратностьВзаиморасчетов), (1.0, 1))
        self.assertNotIn("currency", r.d_fields)

    def test_dry_run_shows_the_rate_of_1c_and_its_date(self):
        c = conn([{"Dt": "2026-02-25T00:00:00", "Rate": 12.5, "Mult": 1}])
        r = c.documents.create_supplier_order("1", "1", ITEMS, b_dryRunIn=True, s_currencyIn="pln")
        self.assertTrue(r.b_ok)
        f = r.d_fields
        self.assertEqual((f["currency"], f["rate"], f["rate_multiplicity"], f["rate_date"]), ("PLN", 12.5, 1, "2026-02-25"))
        self.assertIn("1С", f["rate_source"])
        self.assertTrue(any("давній" in w and "25.02.2026" in w for w in r.l_warnings))
        c.c_v8.Documents.ЗаказПоставщику.CreateDocument.assert_not_called()

    def test_recent_rate_has_no_stale_warning(self):
        from datetime import datetime
        s_today = datetime.now().strftime("%Y-%m-%dT00:00:00")
        r = conn([{"Dt": s_today, "Rate": 46.9, "Mult": 1}]).documents.create_supplier_order("1", "1", ITEMS, b_dryRunIn=True, s_currencyIn="USD")
        self.assertFalse(any("давній" in w for w in r.l_warnings))

    def test_given_rate_is_used_and_written_to_the_document(self):
        c = conn(read_only=False)
        r = c.documents.create_supplier_order("1", "1", ITEMS, s_currencyIn="EUR", n_rateIn=51.5)
        doc = c.c_v8.Documents.ЗаказПоставщику.CreateDocument.return_value
        self.assertEqual((doc.КурсВзаиморасчетов, doc.КратностьВзаиморасчетов), (51.5, 1))
        self.assertEqual(str(doc.ВалютаДокумента), "EUR")
        self.assertEqual((r.d_fields["rate"], r.d_fields["rate_source"]), (51.5, "передано в запиті"))
        self.assertEqual(r.d_fields["total"], 20.0)           # prices are in the document currency

    def test_rate_from_1c_goes_to_the_document(self):
        c = conn([{"Dt": "2026-11-02T00:00:00", "Rate": 46.9, "Mult": 1}], read_only=False)
        c.documents.create_supplier_order("1", "1", ITEMS, s_currencyIn="USD")
        doc = c.c_v8.Documents.ЗаказПоставщику.CreateDocument.return_value
        self.assertEqual((doc.КурсВзаиморасчетов, doc.КратностьВзаиморасчетов), (46.9, 1))

    def test_errors(self):
        self.assertTrue(any("не підтримується" in e for e in conn().documents.create_supplier_order("1", "1", ITEMS, b_dryRunIn=True, s_currencyIn="GBP").l_errors))
        self.assertTrue(any("немає курсу" in e for e in conn([]).documents.create_supplier_order("1", "1", ITEMS, b_dryRunIn=True, s_currencyIn="USD").l_errors))
        self.assertTrue(any("більше 0" in e for e in conn().documents.create_supplier_order("1", "1", ITEMS, b_dryRunIn=True, s_currencyIn="USD", n_rateIn=0).l_errors))
        self.assertTrue(any("гривні" in e for e in conn().documents.create_supplier_order("1", "1", ITEMS, b_dryRunIn=True, s_currencyIn="UAH", n_rateIn=40).l_errors))
        with self.assertRaises(ValidationError):
            conn().documents.create_supplier_order("1", "1", ITEMS, b_dryRunIn=True, n_rateIn=40)

    def test_hryvnia_is_rate_one(self):
        r = conn().documents.create_supplier_order("1", "1", ITEMS, b_dryRunIn=True, s_currencyIn="UAH")
        self.assertTrue(r.b_ok)
        self.assertEqual((r.d_fields["currency"], r.d_fields["rate"]), ("UAH", 1.0))


if __name__ == "__main__":
    unittest.main()
