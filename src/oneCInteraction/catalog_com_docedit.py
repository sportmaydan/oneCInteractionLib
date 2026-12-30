"""COM side of update_document: finding a document, reading it as plain data, and writing the planned values back in ONE transaction.

The arithmetic (sums, VAT, total) is done by the caller (`catalog_docedit`), here values are only assigned, written (posted again when the
document was posted) and checked by reading the document back. Any failure rolls the transaction back. Not run on a real base: check on a copy."""
import re
from datetime import datetime, timedelta

from ._com import com_date, to_simple, uuid_of
from .catalog_edit_base import RowError
from .errors import NotFoundError, OneCError

_PERIOD = re.compile(r"период|період|period|запрет|заборон|закрыт|закрит|prohibit|closed", re.I)
_EPS = 0.005


def _num(c_valIn) -> float:
    try:
        return float(c_valIn or 0)
    except (TypeError, ValueError):
        return 0.0


class DocEditGatewayMixin:
    def _edit_doc_ref(self, s_docIn: str, s_uuidIn: str):
        return getattr(self.c_v8.Documents, s_docIn).GetRef(self.c_v8.NewObject("UUID", s_uuidIn))

    def find_documents(self, s_docIn: str, s_idIn: str, s_dateIn: str = "") -> list:
        """Candidates [{'uuid','number','date'}] (at most 6, newest first) by UUID or by number (optionally limited to a year / month / day)."""
        if "-" in s_idIn and len(s_idIn) in (32, 36):
            try:
                c_ref = self._edit_doc_ref(s_docIn, s_idIn)
                r = self._q(f"SELECT Ссылка AS docRef, Номер AS Num, Дата AS Dt FROM Документ.{s_docIn} WHERE Ссылка = &R", {"R": c_ref}, 1)
            except OneCError:
                r = []
            if r:
                return [{"uuid": r[0]["docRef"], "number": str(r[0]["Num"]).strip(), "date": to_simple(self.c_v8, r[0]["Dt"])}]
        d_par, s_where = {"N": s_idIn}, "Номер = &N"
        if s_dateIn:
            l_p = [int(x) for x in s_dateIn.split("-")]
            dt_from = datetime(l_p[0], l_p[1] if len(l_p) > 1 else 1, l_p[2] if len(l_p) > 2 else 1)
            if len(l_p) == 3:
                dt_to = dt_from + timedelta(days=1)
            elif len(l_p) == 2:
                dt_to = datetime(l_p[0] + (l_p[1] == 12), l_p[1] % 12 + 1, 1)
            else:
                dt_to = datetime(l_p[0] + 1, 1, 1)
            d_par.update({"D1": com_date(dt_from), "D2": com_date(dt_to)})
            s_where += " И Дата >= &D1 И Дата < &D2"
        return [{"uuid": r["docRef"], "number": str(r["Num"]).strip(), "date": to_simple(self.c_v8, r["Dt"])} for r in self._q(
            f"SELECT ПЕРВЫЕ 6 Ссылка AS docRef, Номер AS Num, Дата AS Dt FROM Документ.{s_docIn} WHERE {s_where} УПОРЯДОЧИТЬ ПО Дата УБЫВ", d_par, 6)]

    def _vat_percent_of(self, c_rateIn) -> float:
        m = re.search(r"(\d+(?:[.,]\d+)?)\s*%", str(self.c_v8.String(c_rateIn)))
        return float(m.group(1).replace(",", ".")) if m else 0.0

    def document_snapshot(self, s_docIn: str, s_uuidIn: str) -> dict:
        """{'header': {...}, 'lines': [{line, product_uuid, product_code, product_article, product_name, variety_uuid, variety_name, qty, price, sum, vat,
        vat_percent, discount}]} of the «Товары» table, as the document holds it now."""
        c_obj = self._edit_doc_ref(s_docIn, s_uuidIn).GetObject()
        if c_obj is None:
            raise NotFoundError(f"Документ '{s_docIn}' {s_uuidIn} не знайдено.")
        c_md = c_obj.Метаданные()
        l_attrs = {str(c_md.Реквизиты.Получить(i).Имя) for i in range(c_md.Реквизиты.Количество())}
        d_h = {"uuid": s_uuidIn, "type": s_docIn, "number": str(c_obj.Номер).strip(), "date": to_simple(self.c_v8, c_obj.Дата), "posted": bool(c_obj.Проведен),
               "deleted": bool(c_obj.ПометкаУдаления), "comment": str(c_obj.Комментарий or "") if "Комментарий" in l_attrs else "",
               "total": _num(c_obj.СуммаДокумента) if "СуммаДокумента" in l_attrs else None,
               "use_vat": bool(c_obj.УчитыватьНДС) if "УчитыватьНДС" in l_attrs else False,
               "include_vat": bool(c_obj.СуммаВключаетНДС) if "СуммаВключаетНДС" in l_attrs else False,
               "currency": str(self.c_v8.String(c_obj.ВалютаДокумента)) if "ВалютаДокумента" in l_attrs else ""}
        c_tab = c_obj.Товары
        c_tmd = c_md.ТабличныеЧасти.Товары
        l_cols = {str(c_tmd.Реквизиты.Получить(i).Имя) for i in range(c_tmd.Реквизиты.Количество())}
        l_lines = []
        for i in range(c_tab.Count()):
            c_row = c_tab.Get(i)
            c_p, c_v = c_row.Номенклатура, (c_row.ХарактеристикаНоменклатуры if "ХарактеристикаНоменклатуры" in l_cols else None)
            b_var = c_v is not None and not c_v.IsEmpty()
            l_lines.append({
                "line": i + 1, "product_uuid": uuid_of(self.c_v8, c_p), "product_code": str(c_p.Код).strip(), "product_article": str(c_p.Артикул or "").strip(),
                "product_name": str(c_p.Наименование), "variety_uuid": uuid_of(self.c_v8, c_v) if b_var else "",
                "variety_name": str(c_v.Наименование) if b_var else "", "qty": _num(c_row.Количество), "price": _num(c_row.Цена), "sum": _num(c_row.Сумма),
                "vat": _num(c_row.СуммаНДС) if "СуммаНДС" in l_cols else None,
                "vat_percent": self._vat_percent_of(c_row.СтавкаНДС) if "СтавкаНДС" in l_cols else 0.0,
                "discount": _num(c_row.ПроцентСкидкиНаценки) if "ПроцентСкидкиНаценки" in l_cols else 0.0})
        return {"header": d_h, "lines": l_lines}

    def apply_document_edit(self, s_docIn: str, s_uuidIn: str, l_editsIn: list, s_commentIn, n_totalIn, b_postedIn: bool) -> None:
        """Assigns [{'line','price','qty','variety'(None = leave),'sum','vat'(None = leave)}], the comment (None = leave) and the total (None = leave),
        writes the document (posted again when b_postedIn), reads it back and compares. All inside one transaction: any failure rolls everything back
        and raises RowError (period_closed | document_write_failed | verification_failed)."""
        self.tx_begin()
        try:
            c_ref = self._edit_doc_ref(s_docIn, s_uuidIn)
            c_obj = c_ref.GetObject()
            if c_obj is None:
                raise NotFoundError(f"Документ '{s_docIn}' {s_uuidIn} не знайдено.")
            c_tab = c_obj.Товары
            for e in l_editsIn:
                c_row = c_tab.Get(int(e["line"]) - 1)
                c_row.Цена, c_row.Количество, c_row.Сумма = e["price"], e["qty"], e["sum"]
                if e.get("vat") is not None:
                    c_row.СуммаНДС = e["vat"]
                if e.get("variety") is not None:
                    c_row.ХарактеристикаНоменклатуры = self.ref("variety", e["variety"]) if e["variety"] else self.c_v8.Catalogs.ХарактеристикиНоменклатуры.EmptyRef()
            if s_commentIn is not None:
                c_obj.Комментарий = s_commentIn
            if n_totalIn is not None:
                c_obj.СуммаДокумента = n_totalIn
            c_mode = self.c_v8.DocumentWriteMode.Posting if b_postedIn else self.c_v8.DocumentWriteMode.Write
            try:
                self.conn.com_write(c_obj, f"документ '{s_docIn}' №{c_obj.Номер}", c_mode)
            except OneCError as ex:
                raise RowError("period_closed" if _PERIOD.search(str(ex)) else "document_write_failed", str(ex)) from ex
            self._verify_document_edit(c_ref, l_editsIn, s_commentIn, n_totalIn, b_postedIn)
            self.tx_commit()
        except Exception:
            try:
                self.tx_rollback()
            except Exception as e2:  # noqa: BLE001
                from .log import log_sys
                log_sys(f"update_document: rollback failed: {e2}", 1)
            raise

    def _verify_document_edit(self, c_refIn, l_editsIn: list, s_commentIn, n_totalIn, b_postedIn: bool) -> None:
        c_chk = c_refIn.GetObject()
        if bool(c_chk.Проведен) != b_postedIn:
            raise RowError("verification_failed", f"Після запису документ {'не проведено' if b_postedIn else 'проведено'}, хоча мав бути {'проведений' if b_postedIn else 'непроведений'}. Зміни відкочено.")
        c_tab = c_chk.Товары
        for e in l_editsIn:
            c_row = c_tab.Get(int(e["line"]) - 1)
            for s_f, s_k in (("Цена", "price"), ("Количество", "qty"), ("Сумма", "sum")):
                if abs(_num(getattr(c_row, s_f)) - float(e[s_k])) > _EPS:
                    raise RowError("verification_failed", f"Рядок {e['line']}: після запису {s_f}={_num(getattr(c_row, s_f))}, очікувалось {e[s_k]}. Зміни відкочено.")
        if s_commentIn is not None and str(c_chk.Комментарий or "") != s_commentIn:
            raise RowError("verification_failed", "Коментар після запису не збігся. Зміни відкочено.")
        if n_totalIn is not None and abs(_num(c_chk.СуммаДокумента) - float(n_totalIn)) > _EPS:
            raise RowError("verification_failed", f"Сума документа після запису {_num(c_chk.СуммаДокумента)}, очікувалась {n_totalIn}. Зміни відкочено.")
