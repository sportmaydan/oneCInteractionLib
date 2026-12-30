"""update_document: changing price / quantity / characteristic of rows of an already saved document («Замовлення постачальнику», «Замовлення покупця»).

One call = one document = ONE transaction (all rows or none). Every requested row gets its own result with «було → стане». Rules:
  * `expected_code` of a row must match the product of that row, otherwise the row is a `conflict` and the document is not written;
  * sums of the changed rows, VAT and the document total are recalculated (the discount of a row is kept as the ratio sum / (quantity * price) it had);
  * a posted document is posted again, an unposted one stays unposted; if 1C refuses (closed period, no stock, ...) everything is rolled back and the
    reason is returned; a deletion-marked document is never changed;
  * the change is written to the journal and can be undone with `undo_operation` (the old values are written back and the document is posted again)."""
import re

from ._normalize import norm
from .catalog_edit_base import RowError, _s
from .errors import NotFoundError, OneCError, ValidationError

EDITABLE = {"ЗаказПоставщику", "ЗаказПокупателя"}
ALIASES = {"ЗаказКлиента": "ЗаказПокупателя"}
_EPS = 0.005


def _r2(n: float) -> float:
    return round(n + 1e-12, 2)


def line_sum(n_qtyIn: float, n_priceIn: float, n_oldQtyIn: float, n_oldPriceIn: float, n_oldSumIn: float, n_discountIn: float = 0.0) -> float:
    """New row sum. The discount factor the row had (old sum / (old quantity * old price)) is kept; a row without a base uses its discount percent."""
    n_base = n_oldQtyIn * n_oldPriceIn
    if abs(n_base) > 1e-9:
        n_ratio = n_oldSumIn / n_base
        n_snap = round(n_ratio, 4)
        if abs(_r2(n_base * n_snap) - n_oldSumIn) <= _EPS:
            n_ratio = n_snap
    else:
        n_ratio = 1 - n_discountIn / 100
    return _r2(n_qtyIn * n_priceIn * n_ratio)


def line_vat(n_sumIn: float, n_percentIn: float, b_includedIn: bool) -> float:
    return _r2(n_sumIn * n_percentIn / (100 + n_percentIn)) if b_includedIn else _r2(n_sumIn * n_percentIn / 100)


def _contrib(n_sumIn: float, n_vatIn, b_useVatIn: bool, b_includedIn: bool) -> float:
    return n_sumIn if (not b_useVatIn or b_includedIn or n_vatIn is None) else n_sumIn + n_vatIn


class CatalogDocEditMixin:
    def update_document(self, s_docTypeIn: str, s_numberOrUuidIn: str, l_linesIn: list, s_commentIn=None, s_dateIn: str = "", b_dryRunIn: bool = True) -> dict:
        """lines: [{line_number, expected_code, price?, quantity?, variety_uuid?}] (up to 200); comment: new document comment (None = leave)."""
        self.conn.guard_write(b_dryRunIn)
        s_name = ALIASES.get(_s(s_docTypeIn), _s(s_docTypeIn))
        if s_name not in EDITABLE:
            raise ValidationError(f"Тип документа '{s_docTypeIn}' не підтримується. Можна змінювати: {', '.join(sorted(EDITABLE))}.")
        s_id = _s(s_numberOrUuidIn)
        if not s_id:
            raise ValidationError("Потрібні номер або UUID документа.")
        s_date = _s(s_dateIn)
        if s_date and not re.fullmatch(r"\d{4}(-\d{2}(-\d{2})?)?", s_date):
            raise ValidationError("date: формат РРРР-ММ-ДД (або лише РРРР чи РРРР-ММ).")
        if l_linesIn is None:
            l_linesIn = []
        if not isinstance(l_linesIn, (list, tuple)) or len(l_linesIn) > 200:
            raise ValidationError("lines має бути списком до 200 рядків.")
        if not l_linesIn and s_commentIn is None:
            raise ValidationError("Нічого змінювати: передайте lines і/або comment.")
        with self.conn.lock:
            self.conn.require_connection()
            l_cand = self.gw.find_documents(s_name, s_id, s_date)
            if not l_cand:
                raise NotFoundError(f"Документ {s_name} '{s_id}'{' за ' + s_date if s_date else ''} не знайдено.")
            if len(l_cand) > 1:
                s_list = "; ".join(f"{c['date']} (UUID {c['uuid']})" for c in l_cand)
                raise ValidationError(f"Номер '{s_id}' є в кількох документів {s_name}: вкажіть date (РРРР-ММ-ДД) або UUID. Знайдено: {s_list}.")
            d_snap = self.gw.document_snapshot(s_name, l_cand[0]["uuid"])
            d_h = d_snap["header"]
            d_out = {"tool": "update_document", "dry_run": b_dryRunIn, "operation": None, "database": self.conn.describe_target(),
                     "document": {"type": s_name, "number": d_h["number"], "date": d_h["date"], "uuid": d_h["uuid"], "posted": d_h["posted"],
                                  "will_repost": d_h["posted"], "currency": d_h["currency"]},
                     "summary": {}, "incomplete": False, "warnings": [], "results": []}
            if d_h["deleted"]:
                d_out["document"]["deletion_mark"] = True
                return self._doc_fail_all(d_out, l_linesIn, "document_deleted", "Документ позначений на видалення: його не змінюють.")
            l_rows, l_edits = self._plan_lines(d_snap, l_linesIn)
            n_bad = sum(1 for r in l_rows if r["status"] in ("error", "conflict"))
            b_comment = s_commentIn is not None and s_commentIn != d_h["comment"]
            if s_commentIn is not None:
                d_out["document"]["comment"] = {"was": d_h["comment"], "becomes": s_commentIn}
            n_total_new = d_h["total"]
            if l_edits and d_h["total"] is not None:
                n_total_new = _r2(d_h["total"] + sum(e["_contrib_new"] - e["_contrib_old"] for e in l_edits))
            if d_h["total"] is not None:
                d_out["document"]["total"] = {"was": d_h["total"], "becomes": n_total_new}
            if n_bad:
                for r in l_rows:
                    if r["status"] == "would_change":
                        r["status"], r["reason_code"], r["reason"] = "skipped", "document_not_written", "Документ не змінено: інший рядок має помилку або конфлікт."
                d_out["warnings"].append("Документ не змінено: є рядки з помилкою або конфліктом (документ змінюється лише цілком).")
                return self._doc_finish(d_out, l_rows)
            if not l_edits and not b_comment:
                for r in l_rows:
                    if r["status"] == "would_change":
                        r["status"] = "skipped"
                d_out["warnings"].append("Нічого не змінюється: значення вже такі.")
                return self._doc_finish(d_out, l_rows)
            _K = ("line", "price", "qty", "variety", "sum", "vat")
            d_old = {"lines": [e["_old"] for e in l_edits]}
            d_new = {"lines": [{k: e[k] for k in _K} for e in l_edits]}
            d_old["total"], d_new["total"] = (d_h["total"], n_total_new) if d_h["total"] is not None else (None, None)
            d_old["comment"], d_new["comment"] = (d_h["comment"], s_commentIn) if b_comment else (None, None)
            if b_dryRunIn:
                return self._doc_finish(d_out, l_rows)
            n_op = self.journal.new_operation("update_document", self.conn.describe_target())
            d_out["operation"] = n_op
            try:
                self.gw.apply_document_edit(s_name, d_h["uuid"], d_new["lines"], d_new["comment"], d_new["total"], d_h["posted"])
            except (OneCError, RowError) as e:
                s_code = getattr(e, "code", "document_write_failed")
                d_out["document"]["rolled_back"] = True
                for r in l_rows:
                    r.update(status="error", reason=f"{e} (усе відкочено, документ не змінено)", reason_code=s_code)
                d_out["warnings"].append("1С відмовила: усі зміни відкочено, документ як був.")
                return self._doc_finish(d_out, l_rows)
            d_ch = {"tool": "update_document", "kind": "docfields", "type": s_name, "uuid": d_h["uuid"], "field": "lines", "old": d_old, "new": d_new,
                    "posted": d_h["posted"], "code": d_h["number"], "name": f"{s_name} №{d_h['number']} від {str(d_h['date'])[:10]}"}
            d_e = self.journal.add(n_op, 1, d_ch)
            for r in l_rows:
                if r["status"] == "would_change":
                    r["status"], r["op"] = "changed", d_e["op"]
            d_out["document"]["op"] = d_e["op"]
            return self._doc_finish(d_out, l_rows)

    # ---- helpers ------------------------------------------------------------------------------
    @staticmethod
    def _doc_finish(d_outIn: dict, l_rowsIn: list) -> dict:
        for r in l_rowsIn:
            d_outIn["summary"][r["status"]] = d_outIn["summary"].get(r["status"], 0) + 1
        d_outIn["results"] = l_rowsIn
        return d_outIn

    def _doc_fail_all(self, d_outIn: dict, l_linesIn: list, s_codeIn: str, s_reasonIn: str) -> dict:
        l_rows = [{"index": i, "line_number": (d or {}).get("line_number") if isinstance(d, dict) else None, "status": "error", "reason": s_reasonIn, "reason_code": s_codeIn}
                  for i, d in enumerate(l_linesIn, 1)] or [{"index": 0, "status": "error", "reason": s_reasonIn, "reason_code": s_codeIn}]
        return self._doc_finish(d_outIn, l_rows)

    def _plan_lines(self, d_snapIn: dict, l_linesIn: list):
        d_h, d_by_no = d_snapIn["header"], {ln["line"]: ln for ln in d_snapIn["lines"]}
        l_rows, l_edits, d_seen = [], [], {}
        l_var_ids = sorted({_s(d.get("variety_uuid")) for d in l_linesIn if isinstance(d, dict) and _s(d.get("variety_uuid"))})
        d_vars = self.gw.nodes_by_uuid("variety", l_var_ids) if l_var_ids else {}
        for i, d in enumerate(l_linesIn, 1):
            d_row = {"index": i}
            try:
                if not isinstance(d, dict):
                    raise ValidationError("Рядок має бути обʼєктом.")
                try:
                    n_no = int(d.get("line_number"))
                except (TypeError, ValueError):
                    raise ValidationError("Потрібен line_number (номер рядка документа, з 1).") from None
                d_row["line_number"] = n_no
                if n_no in d_seen:
                    raise ValidationError(f"Рядок {n_no} повторюється в запиті (вже в рядку {d_seen[n_no]}).")
                d_seen[n_no] = i
                s_exp = _s(d.get("expected_code"))
                if not s_exp:
                    raise ValidationError("Потрібен expected_code (код або артикул товару цього рядка): захист від зсуву номерів.")
                ln = d_by_no.get(n_no)
                if ln is None:
                    raise NotFoundError(f"У документі немає рядка {n_no} (рядків: {len(d_by_no)}).")
                d_row["product"] = {"code": ln["product_code"], "article": ln["product_article"], "name": ln["product_name"]}
                if norm(s_exp) not in (norm(ln["product_code"]), norm(ln["product_article"])):
                    d_row.update(status="conflict", reason=f"У рядку {n_no} товар з кодом {ln['product_code']} (артикул {ln['product_article'] or '—'}), очікувався {s_exp}: нічого не записано.",
                                 reason_code="conflict", actual_code=ln["product_code"], expected_code=s_exp)
                    l_rows.append(d_row)
                    continue
                n_price, n_qty, s_var = ln["price"], ln["qty"], None
                if d.get("price") is not None:
                    n_price = self._num(d["price"], "price", b_zeroIn=True)
                if d.get("quantity") is not None:
                    n_qty = self._num(d["quantity"], "quantity")
                if _s(d.get("variety_uuid")):
                    s_var = _s(d["variety_uuid"])
                    d_v = d_vars.get(s_var)
                    if d_v is None:
                        raise NotFoundError(f"Характеристику {s_var} не знайдено.")
                    if d_v["owner_uuid"] != ln["product_uuid"] or d_v["deleted"]:
                        raise ValidationError(f"Характеристика {s_var} не належить товару рядка {n_no} або позначена на видалення.")
                if d.get("price") is None and d.get("quantity") is None and s_var is None:
                    raise ValidationError("У рядку немає що змінювати: вкажіть price, quantity або variety_uuid.")
                n_sum = line_sum(n_qty, n_price, ln["qty"], ln["price"], ln["sum"], ln["discount"])
                n_vat = line_vat(n_sum, ln["vat_percent"], d_h["include_vat"]) if d_h["use_vat"] and ln["vat"] is not None else None
                b_same = abs(n_price - ln["price"]) < 1e-9 and abs(n_qty - ln["qty"]) < 1e-9 and (s_var is None or s_var == ln["variety_uuid"])
                d_row["was"] = {"price": ln["price"], "quantity": ln["qty"], "sum": ln["sum"], "vat": ln["vat"], "variety": ln["variety_name"] or None}
                d_row["becomes"] = {"price": n_price, "quantity": n_qty, "sum": n_sum, "vat": n_vat if n_vat is not None else ln["vat"],
                                    "variety": (d_vars[s_var]["name"] if s_var else ln["variety_name"]) or None}
                if b_same:
                    d_row.update(status="skipped", reason="Значення вже такі.", reason_code="unchanged")
                    l_rows.append(d_row)
                    continue
                if n_vat is not None:
                    n_model_old = line_vat(ln["sum"], ln["vat_percent"], d_h["include_vat"])
                    if abs(n_model_old - ln["vat"]) > 0.011:
                        d_row["warning"] = f"ПДВ рядка раніше порахований інакше ({ln['vat']}, за ставкою {ln['vat_percent']}% вийшло б {n_model_old}): перераховано за ставкою."
                d_row["status"] = "would_change"
                l_edits.append({"line": n_no, "price": n_price, "qty": n_qty, "variety": s_var, "sum": n_sum, "vat": n_vat,
                                "_old": {"line": n_no, "price": ln["price"], "qty": ln["qty"], "variety": ln["variety_uuid"] if s_var is not None else None,
                                               "sum": ln["sum"], "vat": ln["vat"]},
                                "_contrib_new": _contrib(n_sum, n_vat, d_h["use_vat"], d_h["include_vat"]),
                                "_contrib_old": _contrib(ln["sum"], ln["vat"], d_h["use_vat"], d_h["include_vat"])})
            except (ValidationError, NotFoundError) as e:
                d_row.update(status="error", reason=str(e), reason_code="invalid" if isinstance(e, ValidationError) else "not_found")
            l_rows.append(d_row)
        return l_rows, l_edits

    @staticmethod
    def _num(c_valIn, s_nameIn: str, b_zeroIn: bool = False) -> float:
        try:
            n = float(c_valIn)
        except (TypeError, ValueError):
            raise ValidationError(f"{s_nameIn}: потрібне число, отримано {c_valIn!r}.") from None
        if n < 0 or (n == 0 and not b_zeroIn):
            raise ValidationError(f"{s_nameIn}: має бути {'не менше 0' if b_zeroIn else 'більше 0'}.")
        return n

    # ---- application, undo (called from CatalogEditManager) ----------------------------------------
    def _apply_docfields(self, d_chIn: dict) -> None:
        d = d_chIn["new"]
        self.gw.apply_document_edit(d_chIn["type"], d_chIn["uuid"], d["lines"], d["comment"], d["total"], d_chIn["posted"])

    def _revert_docfields(self, d_chIn: dict) -> None:
        d = d_chIn["old"]
        l_edits = []
        for e_old, e_new in zip(d["lines"], d_chIn["new"]["lines"]):
            l_edits.append({"line": e_old["line"], "price": e_old["price"], "qty": e_old["qty"], "sum": e_old["sum"], "vat": e_old["vat"],
                            "variety": e_old["variety"]})
        self.gw.apply_document_edit(d_chIn["type"], d_chIn["uuid"], l_edits, d["comment"], d["total"], d_chIn["posted"])

    def _differs_docfields(self, d_eIn: dict) -> str:
        d_snap = self.gw.document_snapshot(d_eIn["type"], d_eIn["uuid"])
        d_h, d_by_no = d_snap["header"], {ln["line"]: ln for ln in d_snap["lines"]}
        if d_h["deleted"]:
            return "Документ позначений на видалення."
        if d_h["posted"] != d_eIn["posted"]:
            return "Після операції змінився стан проведення документа."
        d_new = d_eIn["new"]
        for e in d_new["lines"]:
            ln = d_by_no.get(e["line"])
            if ln is None or abs(ln["price"] - e["price"]) > 1e-9 or abs(ln["qty"] - e["qty"]) > 1e-9 or abs(ln["sum"] - e["sum"]) > _EPS or \
                    (e["variety"] is not None and ln["variety_uuid"] != e["variety"]):
                return f"Після операції рядок {e['line']} документа змінили."
        if d_new["comment"] is not None and d_h["comment"] != d_new["comment"]:
            return "Після операції коментар документа змінили."
        if d_new["total"] is not None and d_h["total"] is not None and abs(d_h["total"] - d_new["total"]) > _EPS:
            return "Після операції суму документа змінили."
        return ""
