"""update_document: rows of a saved order (arithmetic and rules in catalog_docedit; 1C side is the fake gateway)."""
import pytest

from _fake_catalog import make_catalog
from oneCInteraction import NotFoundError, ReadOnlyError, ValidationError
from oneCInteraction.catalog_docedit import line_sum, line_vat

SO = "ЗаказПоставщику"


def statuses(r):
    return [x["status"] for x in r["results"]]


def test_price_change_in_a_posted_order_recalculates_sum_vat_and_total_and_reposts():
    conn, gw = make_catalog()
    r = conn.catalog.update_document(SO, "d-so", [{"line_number": 1, "expected_code": "00000010010", "price": 110}], b_dryRunIn=False)
    assert statuses(r) == ["changed"] and r["document"]["will_repost"] is True and r["operation"]
    row = r["results"][0]
    assert row["was"]["price"] == 100.0 and row["becomes"]["price"] == 110.0
    assert (row["was"]["sum"], row["becomes"]["sum"]) == (200.0, 220.0) and (row["was"]["vat"], row["becomes"]["vat"]) == (33.33, 36.67)
    assert r["document"]["total"] == {"was": 330.0, "becomes": 350.0}          # sums include VAT: the total moves by the change of the sum
    d = gw.edocs["d-so"]
    assert d["lines"][0]["price"] == 110.0 and d["lines"][0]["sum"] == 220.0 and d["lines"][0]["vat"] == 36.67 and d["header"]["total"] == 350.0
    assert d["header"]["posted"] is True and gw.writes == [("apply_document_edit", "d-so", True)]
    assert d["lines"][1]["price"] == 130.0                                       # the other line is untouched


def test_dry_run_shows_was_and_becomes_and_writes_nothing():
    conn, gw = make_catalog()
    r = conn.catalog.update_document(SO, "d-so", [{"line_number": 2, "expected_code": "ART-P2", "quantity": 3}], s_commentIn="нова примітка")
    assert r["dry_run"] is True and r["operation"] is None and statuses(r) == ["would_change"]
    assert r["results"][0]["becomes"]["sum"] == 390.0 and r["document"]["comment"] == {"was": "WE001827", "becomes": "нова примітка"}
    assert gw.writes == [] and gw.edocs["d-so"]["header"]["comment"] == "WE001827" and conn.catalog_journal.entries() == []


def test_unposted_document_stays_unposted_and_the_discount_is_kept():
    conn, gw = make_catalog()
    r = conn.catalog.update_document("ЗаказПокупателя", "d-co", [{"line_number": 1, "expected_code": "00000010002", "price": 200, "quantity": 3}], b_dryRunIn=False)
    assert statuses(r) == ["changed"] and r["document"]["will_repost"] is False
    assert gw.edocs["d-co"]["lines"][0]["sum"] == 540.0                        # 3 * 200 * 0.9
    assert gw.edocs["d-co"]["header"]["total"] == 540.0 and gw.edocs["d-co"]["header"]["posted"] is False
    assert gw.writes == [("apply_document_edit", "d-co", False)]


def test_wrong_expected_code_is_a_conflict_and_nothing_is_written_even_for_good_rows():
    conn, gw = make_catalog()
    r = conn.catalog.update_document(SO, "d-so", [{"line_number": 1, "expected_code": "00000010010", "price": 110}, {"line_number": 2, "expected_code": "00000099999", "price": 1}], b_dryRunIn=False)
    assert statuses(r) == ["skipped", "conflict"] and r["results"][1]["actual_code"] == "00000010002"
    assert r["results"][0]["reason_code"] == "document_not_written" and r["operation"] is None
    assert gw.writes == [] and gw.edocs["d-so"]["lines"][0]["price"] == 100.0


@pytest.mark.parametrize("line, text", [
    ({"line_number": 9, "expected_code": "x", "price": 1}, "немає рядка"),
    ({"line_number": 1, "price": 1}, "expected_code"),
    ({"line_number": 1, "expected_code": "00000010010"}, "що змінювати"),
    ({"line_number": 1, "expected_code": "00000010010", "price": -5}, "price"),
    ({"line_number": 1, "expected_code": "00000010010", "quantity": 0}, "quantity"),
    ({"line_number": 1, "expected_code": "00000010010", "price": "abc"}, "число"),
    ({"line_number": 1, "expected_code": "00000010010", "variety_uuid": "var-3"}, "не належить"),
    ({"expected_code": "00000010010", "price": 1}, "line_number"),
    ("text", "обʼєктом")])
def test_row_errors(line, text):
    conn, gw = make_catalog()
    r = conn.catalog.update_document(SO, "d-so", [line], b_dryRunIn=False)
    assert statuses(r) == ["error"] and text in r["results"][0]["reason"] and gw.writes == []


def test_one_bad_row_blocks_the_document_and_an_unchanged_row_is_skipped():
    conn, gw = make_catalog()
    r = conn.catalog.update_document(SO, "d-so", [{"line_number": 2, "expected_code": "00000010002", "price": 130}, {"line_number": 1, "expected_code": "00000010010", "price": 1},
                                                  {"line_number": 1, "expected_code": "00000010010", "price": 2}])
    assert statuses(r) == ["skipped", "skipped", "error"] and r["results"][0]["reason_code"] == "unchanged" and "повторюється" in r["results"][2]["reason"]


def test_variety_of_the_same_product_can_be_changed():
    conn, gw = make_catalog()
    r = conn.catalog.update_document(SO, "d-so", [{"line_number": 1, "expected_code": "00000010010", "variety_uuid": "var-2"}], b_dryRunIn=False)
    assert statuses(r) == ["changed"] and gw.edocs["d-so"]["lines"][0]["variety_uuid"] == "var-2" and r["results"][0]["becomes"]["variety"] == "Розмір: L"


def test_refusal_of_1c_rolls_everything_back_and_returns_the_reason():
    conn, gw = make_catalog()
    gw.edit_error = "Дата запрета изменения данных: період закритий"
    r = conn.catalog.update_document(SO, "d-so", [{"line_number": 1, "expected_code": "00000010010", "price": 110}, {"line_number": 2, "expected_code": "00000010002", "price": 1}], b_dryRunIn=False)
    assert statuses(r) == ["error", "error"] and r["results"][0]["reason_code"] == "period_closed" and "закритий" in r["results"][0]["reason"]
    assert r["document"]["rolled_back"] is True and gw.edocs["d-so"]["lines"][0]["price"] == 100.0 and conn.catalog_journal.entries() == []


def test_deleted_document_is_refused_and_lookup_errors():
    conn, gw = make_catalog()
    r = conn.catalog.update_document(SO, "d-del", [{"line_number": 1, "expected_code": "x", "price": 1}], b_dryRunIn=False)
    assert statuses(r) == ["error"] and r["results"][0]["reason_code"] == "document_deleted" and gw.writes == []
    with pytest.raises(NotFoundError):
        conn.catalog.update_document(SO, "nope", [{"line_number": 1, "expected_code": "x", "price": 1}])
    with pytest.raises(ValidationError, match="не підтримується"):
        conn.catalog.update_document("РеализацияТоваровУслуг", "d-so", [{"line_number": 1, "expected_code": "x", "price": 1}])
    with pytest.raises(ValidationError):
        conn.catalog.update_document(SO, "d-so", [])


def test_same_number_in_two_years_needs_a_date():
    conn, gw = make_catalog()
    gw.edocs["d-so2"] = {"header": {**gw.edocs["d-so"]["header"], "uuid": "d-so2", "date": "2025-02-10T10:00:00"}, "lines": gw.edocs["d-so"]["lines"]}
    with pytest.raises(ValidationError, match="date"):
        conn.catalog.update_document(SO, "00000000079", [{"line_number": 1, "expected_code": "00000010010", "price": 1}])
    r = conn.catalog.update_document(SO, "00000000079", [{"line_number": 1, "expected_code": "00000010010", "price": 1}], s_dateIn="2025")
    assert r["document"]["uuid"] == "d-so2"
    with pytest.raises(ValidationError):
        conn.catalog.update_document(SO, "00000000079", [{"line_number": 1, "expected_code": "x", "price": 1}], s_dateIn="25")


def test_read_only_refuses_a_real_run_only():
    conn, gw = make_catalog(read_only=True)
    conn.catalog.update_document(SO, "d-so", [{"line_number": 1, "expected_code": "00000010010", "price": 110}])
    with pytest.raises(ReadOnlyError):
        conn.catalog.update_document(SO, "d-so", [{"line_number": 1, "expected_code": "00000010010", "price": 110}], b_dryRunIn=False)


def test_undo_restores_the_old_values_and_detects_later_changes():
    conn, gw = make_catalog()
    before = {k: (v if not isinstance(v, (dict, list)) else repr(v)) for k, v in gw.edocs["d-so"]["header"].items()}
    lines0 = [dict(x) for x in gw.edocs["d-so"]["lines"]]
    r = conn.catalog.update_document(SO, "d-so", [{"line_number": 1, "expected_code": "00000010010", "price": 110}], s_commentIn="x", b_dryRunIn=False)
    u = conn.catalog.undo_operation(str(r["operation"]), True)
    assert statuses(u) == ["would_change"] and gw.edocs["d-so"]["lines"][0]["price"] == 110.0
    u = conn.catalog.undo_operation(str(r["operation"]), False)
    assert statuses(u) == ["changed"]
    assert gw.edocs["d-so"]["lines"] == lines0 and gw.edocs["d-so"]["header"]["comment"] == "WE001827" and gw.edocs["d-so"]["header"]["total"] == 330.0
    assert statuses(conn.catalog.undo_operation(str(r["operation"]), False)) == ["skipped"]
    # a later manual change blocks the undo
    r = conn.catalog.update_document(SO, "d-so", [{"line_number": 1, "expected_code": "00000010010", "price": 120}], b_dryRunIn=False)
    gw.edocs["d-so"]["lines"][0]["price"] = 150.0
    assert statuses(conn.catalog.undo_operation(str(r["operation"]), False)) == ["conflict"] and gw.edocs["d-so"]["lines"][0]["price"] == 150.0
    del before


def test_arithmetic_helpers():
    assert line_sum(3, 200, 2, 100, 180, 10) == 540.0 and line_sum(2, 5, 0, 0, 0, 20) == 8.0 and line_sum(1, 33.33, 3, 33.33, 99.99) == 33.33
    assert line_vat(220, 20, True) == 36.67 and line_vat(100, 20, False) == 20.0
