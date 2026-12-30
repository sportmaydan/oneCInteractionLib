"""set_barcodes: EAN-13 for cards and characteristics (rules in catalog_barcodes; 1C side is the fake gateway)."""
from _fake_catalog import make_catalog
from oneCInteraction.catalog_barcodes import ean13_check_digit, ean13_valid


def statuses(r):
    return [x["status"] for x in r["results"]]


def ean(body12: str) -> str:
    return body12 + str(ean13_check_digit(body12))


def test_check_digit_matches_the_sample_of_the_base():
    assert ean13_valid("2000985449854") and ean13_valid("2000985449847") and not ean13_valid("2000985449855")
    assert ean("200098544985") == "2000985449854"


def test_generated_barcode_follows_the_running_number_and_dry_run_writes_nothing():
    conn, gw = make_catalog()
    gw.barcodes.append({"id": "bx", "owner": "p1", "variety": "", "barcode": "2000985449854"})      # last internal barcode of the base
    gw.barcodes.append({"id": "by", "owner": "p3", "variety": "", "barcode": "2001001196271"})      # another scheme: must not become the base of the sequence
    n = len(gw.barcodes)
    r = conn.catalog.set_barcodes([{"code": "00000010002"}])
    assert r["dry_run"] is True and statuses(r) == ["would_change"]
    row = r["results"][0]
    assert row["barcode"] == ean("200098544986") and row["generated"] is True and row["barcode_type"] == "EAN13"
    assert len(gw.barcodes) == n and gw.writes == [] and conn.catalog_journal.entries() == []


def test_card_without_characteristics_and_two_colours_of_one_card():
    conn, gw = make_catalog()
    gw.barcodes.append({"id": "bx", "owner": "p1", "variety": "", "barcode": "2000985449854"})
    r = conn.catalog.set_barcodes([{"code": "00000010002"}, {"code": "00000010010", "variety_uuid": "var-1"}, {"code": "00000010010", "variety_uuid": "var-2"}], False)
    assert statuses(r) == ["changed"] * 3
    codes = [x["barcode"] for x in r["results"]]
    assert codes == [ean("200098544986"), ean("200098544987"), ean("200098544988")]
    assert {(b["owner"], b["variety"]) for b in gw.barcodes if b["barcode"] in codes} == {("p2", ""), ("pv", "var-1"), ("pv", "var-2")}
    assert all(e["kind"] == "barcode" for e in conn.catalog_journal.entries(str(r["operation"])))


def test_existing_barcode_is_kept_and_returned_as_exists():
    conn, gw = make_catalog()
    n = len(gw.barcodes)
    r = conn.catalog.set_barcodes([{"code": "00000010001", "barcode": ean("200000000999")}], False)
    assert statuses(r) == ["exists"] and r["results"][0]["barcode"] == "333" and r["results"][0]["requested_barcode"] == ean("200000000999")
    assert len(gw.barcodes) == n and gw.writes == []


def test_second_row_for_the_same_target_in_one_batch_is_exists():
    conn, gw = make_catalog()
    r = conn.catalog.set_barcodes([{"code": "00000010002"}, {"code": "00000010002"}], False)
    assert statuses(r) == ["changed", "exists"] and r["results"][1]["barcode"] == r["results"][0]["barcode"]


def test_given_barcode_is_checked_and_written_as_it_is():
    conn, gw = make_catalog()
    r = conn.catalog.set_barcodes([{"code": "00000010002", "barcode": "4006381333931"}, {"code": "00000010003", "barcode": "4006381333932"},
                                   {"code": "00000010003", "barcode": "12345"}, {"code": "00000010003", "barcode": "40063813339AB"}], False)
    assert statuses(r) == ["changed", "error", "error", "error"]
    assert r["results"][0]["generated"] is False and r["results"][0]["barcode"] == "4006381333931"
    assert "контрольна цифра" in r["results"][1]["reason"] and "4006381333931"[-1] in r["results"][1]["reason"]
    assert [b for b in gw.barcodes if b["barcode"] == "4006381333931"][0]["owner"] == "p2"
    assert not any(b["barcode"] in ("4006381333932", "12345") for b in gw.barcodes)


def test_barcode_of_another_card_is_an_error_with_its_code():
    conn, gw = make_catalog()
    gw.barcodes.append({"id": "bx", "owner": "p1", "variety": "", "barcode": "4006381333931"})
    r = conn.catalog.set_barcodes([{"code": "00000010002", "barcode": "4006381333931"}, {"code": "00000010003", "barcode": "4006381333931"}], False)
    assert statuses(r) == ["error", "error"]
    assert r["results"][0]["reason_code"] == "barcode_taken" and "00000010001" in r["results"][0]["reason"] and r["results"][0]["taken_by"]["code"] == "00000010001"
    assert gw.writes == []
    # inside one dry-run batch the first row would take it, the second is refused; a real run refuses it because the barcode is already written
    r = conn.catalog.set_barcodes([{"code": "00000010002", "barcode": "5901234123457"}, {"code": "00000010003", "barcode": "5901234123457"}])
    assert statuses(r) == ["would_change", "error"] and "цієї пачки" in r["results"][1]["reason"]
    r = conn.catalog.set_barcodes([{"code": "00000010002", "barcode": "5901234123457"}, {"code": "00000010003", "barcode": "5901234123457"}], False)
    assert statuses(r) == ["changed", "error"] and "00000010002" in r["results"][1]["reason"]


def test_card_is_found_by_article_and_bad_rows_do_not_stop_the_batch():
    conn, gw = make_catalog()
    r = conn.catalog.set_barcodes([{"code": "ART-P2"}, {"code": "nope"}, {"code": "ART-DUP"}, {"code": "00000019999"}, {"code": "00000010010", "variety_uuid": "var-3"}, {}])
    assert statuses(r) == ["would_change", "error", "error", "forbidden", "error", "error"]
    assert r["results"][0]["card"]["code"] == "00000010002" and "неоднозначний" in r["results"][2]["reason"]
    assert "іншій картці" in r["results"][4]["reason"]


def test_card_with_characteristics_gets_a_hint_when_no_variety_is_given():
    conn, _ = make_catalog()
    r = conn.catalog.set_barcodes([{"code": "00000010010"}])
    assert statuses(r) == ["would_change"] and "variety_uuid" in r["results"][0]["note"]


def test_generation_skips_taken_numbers():
    conn, gw = make_catalog()
    gw.barcodes.append({"id": "bx", "owner": "p1", "variety": "", "barcode": ean("200000000005")})
    gw.barcodes.append({"id": "by", "owner": "p3", "variety": "", "barcode": "4006381333931"})
    real = gw.max_internal_barcode
    gw.max_internal_barcode = lambda p, l: real(p, l) - 1          # the base says 4, but 5 is taken
    r = conn.catalog.set_barcodes([{"code": "00000010002"}])
    assert r["results"][0]["barcode"] == ean("200000000006")


def test_undo_removes_the_barcode_and_conflict_when_it_was_changed():
    conn, gw = make_catalog()
    r = conn.catalog.set_barcodes([{"code": "00000010002"}, {"code": "00000010003"}], False)
    code2, code3 = r["results"][0]["barcode"], r["results"][1]["barcode"]
    u = conn.catalog.undo_operation(str(r["operation"]), True)
    assert [x["status"] for x in u["results"]] == ["would_change"] * 2 and any(b["barcode"] == code2 for b in gw.barcodes)
    gw.barcodes = [b for b in gw.barcodes if b["barcode"] != code3]                 # somebody deleted one by hand
    u = conn.catalog.undo_operation(str(r["operation"]), False)
    assert sorted(x["status"] for x in u["results"]) == ["changed", "conflict"]
    assert not any(b["barcode"] == code2 for b in gw.barcodes)
    again = conn.catalog.undo_operation(str(r["operation"]), False)
    assert sorted(x["status"] for x in again["results"]) == ["conflict", "skipped"]


def test_write_failure_is_reported_for_the_row_only():
    conn, gw = make_catalog()
    gw.fail_on = ("add_barcode", None)
    r = conn.catalog.set_barcodes([{"code": "00000010002"}], False)
    assert statuses(r) == ["error"] and "boom" in r["results"][0]["reason"] and not any(b["owner"] == "p2" for b in gw.barcodes)


def test_ean13_type_is_picked_by_name_in_python_not_compared_in_the_query():
    from _fakes import make_conn, FakeRef
    from oneCInteraction.catalog_com import ComGateway
    seen = {}

    def rows(text, params):
        seen["q"] = text
        return [{"Kind": "kind-code128", "KindName": "Code128"}, {"Kind": "kind-ean13", "KindName": "EAN13"}]
    gw = ComGateway(make_conn(rows))
    assert gw.barcode_type_ean13() == "kind-ean13"
    assert "DISTINCT" in seen["q"] and "ПРЕДСТАВЛЕНИЕ(ТипШтрихкода)" in seen["q"] and "WHERE" not in seen["q"] and "&" not in seen["q"]
    assert ComGateway(make_conn(lambda t, p: [{"Kind": "k", "KindName": "Code128"}])).barcode_type_ean13() is None
    assert ComGateway(make_conn([])).barcode_type_ean13() is None


def _com_gw(owned=False):
    from unittest.mock import MagicMock
    from _fakes import make_conn
    from oneCInteraction.catalog_com import ComGateway
    conn = make_conn([])
    conn.c_v8.InformationRegisters = MagicMock()
    gw = ComGateway(conn)
    gw.barcode_owners = lambda code: [{"owner_uuid": "u", "variety_uuid": ""}] if (owned or getattr(gw, "_written", False)) else []
    gw.barcode_type_ean13 = lambda: "EAN13-VALUE"
    conn.c_v8.Catalogs.Качество.Новый.IsEmpty.return_value = False
    card = MagicMock()
    gw.ref = lambda kind, uuid: card
    return gw, card


def test_add_barcode_fills_every_field_like_1c_does():
    gw, card = _com_gw()
    c_rec = gw.c_v8.InformationRegisters.Штрихкоды.CreateRecordSet.return_value.Add.return_value
    c_set = gw.c_v8.InformationRegisters.Штрихкоды.CreateRecordSet.return_value
    c_set.Write.side_effect = lambda replace: setattr(gw, "_written", True)
    gw.add_barcode("u", "", "2000985449861")
    assert (c_rec.Штрихкод, c_rec.ТипШтрихкода, c_rec.Владелец) == ("2000985449861", "EAN13-VALUE", card)
    assert c_rec.ЕдиницаИзмерения == card.ЕдиницаХраненияОстатков
    assert c_rec.Качество == gw.c_v8.Catalogs.Качество.Новый and c_rec.СерияНоменклатуры == gw.c_v8.Catalogs.СерииНоменклатуры.EmptyRef.return_value
    assert c_rec.ХарактеристикаНоменклатуры == gw.c_v8.Catalogs.ХарактеристикиНоменклатуры.EmptyRef.return_value
    c_set.Write.assert_called_once_with(False)


def test_add_barcode_failure_names_the_step_and_keeps_the_1c_text():
    import pytest
    from oneCInteraction import OneCError
    gw, _ = _com_gw()
    gw.c_v8.InformationRegisters.Штрихкоды.CreateRecordSet.return_value.Write.side_effect = RuntimeError("Поле не знайдено: Качество")
    with pytest.raises(OneCError) as ei:
        gw.add_barcode("u", "", "2000985449861")
    assert "запис набору" in str(ei.value) and "Поле не знайдено" in str(ei.value) and "2000985449861" in str(ei.value)
