"""get_product: barcodes of the card and of each characteristic."""
from _fakes import make_conn, FakeRef


def _conn(l_barcodes):
    def rows(text, params):
        if "Chars.Ссылка AS CharRef" in text:
            return [{"CharRef": FakeRef("Червоний", s_uuid="aaaa"), "CharName": "Червоний", "WarehouseName": "Основной", "RetailPrice": 10, "RetailPriceDate": None,
                     "WholesalePrice": 8, "WholesalePriceDate": None, "PurchasePrice": 5, "PurchasePriceDate": None, "Quantity": 1},
                    {"CharRef": FakeRef("Синій", s_uuid="bbbb"), "CharName": "Синій", "WarehouseName": "Основной", "RetailPrice": 10, "RetailPriceDate": None,
                     "WholesalePrice": 8, "WholesalePriceDate": None, "PurchasePrice": 5, "PurchasePriceDate": None, "Quantity": 2}]
        return []
    c = make_conn(rows)
    c.get_price_type_ref = lambda s: FakeRef(s)
    c.characteristics.get = lambda ref, name: []
    c.nomenclature.c_connection.query_rows = lambda t, p=None, n=None: l_barcodes if "Штрихкоды" in t else []
    return c


def test_card_and_characteristic_barcodes_are_returned():
    c = _conn([{"Code": "2000985449830", "charRef": "aaaa"}, {"Code": "2000985449847", "charRef": "bbbb"}, {"Code": "4006381333931", "charRef": ""}])
    n = c.nomenclature._fetch_details(FakeRef("p"), "Товар", "ART", "d", "шт", "u1", "00000017877")
    assert n.barcodes == ["4006381333931"]
    assert {v.char_uuid: v.barcodes for v in n.varieties} == {"aaaa": ["2000985449830"], "bbbb": ["2000985449847"]}
    d = n.to_dict()
    assert d["barcodes"] == ["4006381333931"] and sorted(v["barcodes"][0] for v in d["varieties"]) == ["2000985449830", "2000985449847"]


def test_card_without_barcodes_has_empty_lists():
    n = _conn([]).nomenclature._fetch_details(FakeRef("p"), "Товар", "ART", "d", "шт", "u1", "1")
    assert n.barcodes == [] and all(v.barcodes == [] for v in n.varieties)
