"""set_barcodes: EAN-13 barcodes of cards and their characteristics.

Where the base keeps them: РегистрСведений.Штрихкоды (one record per barcode: owner card, characteristic, type, unit). A card without
characteristics has a record with an empty characteristic; a card with characteristics has one record per characteristic.

Internal barcodes of this base are EAN-13 `200` + a 9-digit running number + the check digit (card 00000018104 -> 2000985449854, the numbers of the
characteristics of one card follow each other). The next number is the largest one below `Connection.catalog_barcode_seq_limit` plus one
(bigger numbers belong to other schemes), skipping anything that is taken. This was derived from the data: the 1C generator itself is not
in the metadata dump, so compare the first generated barcode of a dry run with the last one of the base before the first real run.

Rules (see the tool description): a given barcode must have a correct EAN-13 check digit and be free; an existing barcode of the same card /
characteristic is never changed (status `exists`, the present barcode is returned); a barcode of another card is an error with that card's code."""
from .catalog_edit_base import _Plan, _s, _view
from .errors import ValidationError

PREFIX = "200"
SEQ_LIMIT = 100_000_000


def ean13_check_digit(s_bodyIn: str) -> int:
    """Check digit of the first 12 digits of an EAN-13."""
    n = sum(int(c) * (3 if i % 2 else 1) for i, c in enumerate(s_bodyIn))
    return (10 - n % 10) % 10


def ean13_valid(s_codeIn: str) -> bool:
    return len(s_codeIn) == 13 and s_codeIn.isdigit() and ean13_check_digit(s_codeIn[:12]) == int(s_codeIn[12])


class CatalogBarcodesMixin:
    # ---- generating ------------------------------------------------------------------
    def _next_barcode(self, c_ctxIn) -> str:
        s_pre = getattr(self.conn, "catalog_barcode_prefix", PREFIX) or PREFIX
        n_lim = int(getattr(self.conn, "catalog_barcode_seq_limit", SEQ_LIMIT) or SEQ_LIMIT)
        if c_ctxIn.bc_seq is None:
            c_ctxIn.bc_seq = self.gw.max_internal_barcode(s_pre, n_lim)
        n_digits = 12 - len(s_pre)
        for _ in range(1000):
            c_ctxIn.bc_seq += 1
            if c_ctxIn.bc_seq >= 10 ** n_digits:
                raise ValidationError("Внутрішні штрихкоди вичерпано: нова послідовність потребує іншого префікса.")
            s_body = s_pre + str(c_ctxIn.bc_seq).zfill(n_digits)
            s_code = s_body + str(ean13_check_digit(s_body))
            if s_code not in c_ctxIn.bc_taken and not self.gw.barcode_owners(s_code):
                return s_code
        raise ValidationError("Не вдалося підібрати вільний штрихкод (1000 зайнятих поспіль).")

    # ---- the tool ------------------------------------------------------------------------
    def set_barcodes(self, l_itemsIn: list, b_dryRunIn: bool = True) -> dict:
        """items: [{code, variety_uuid?, barcode?}]. code = code or article of the card; variety_uuid = a characteristic of it (then the barcode
        belongs to the characteristic, otherwise to the card itself); barcode = a factory EAN-13 (checked and written as it is), without it an
        internal one is generated."""
        def prepare(c_ctx, l_it):
            l_codes = sorted({_s(d.get("code")) for d in l_it if _s(d.get("code"))})
            for s_c, l_n in self.gw.nodes_by_codes("nomenclature", l_codes).items():
                c_ctx.cards[s_c] = [n for n in l_n if not n.get("is_group")]
            l_left = [c for c in l_codes if not c_ctx.cards.get(c)]
            if l_left:
                for s_a, l_n in self.gw.cards_by_article(l_left).items():
                    c_ctx.cards.setdefault(s_a, l_n)

        def plan(c_ctx, d):
            s_code, s_var, s_bc = _s(d.get("code")), _s(d.get("variety_uuid")), _s(d.get("barcode"))
            if not s_code:
                raise ValidationError("Не вказано code (код або артикул картки).")
            d_card = c_ctx.card(s_code)
            d_row = {"card": _view(d_card)}
            if c_ctx.in_forbidden(d_card):
                return _Plan.refuse("forbidden", "forbidden_group", "Картка лежить у забороненій групі.", **d_row)
            if d_card["deleted"]:
                raise ValidationError("Картка позначена на видалення.")
            d_variety = None
            if s_var:
                d_variety = c_ctx.variety(s_var)
                if d_variety["owner_uuid"] != d_card["uuid"]:
                    raise ValidationError(f"Характеристика {s_var} належить іншій картці.")
                if d_variety["deleted"]:
                    raise ValidationError("Характеристика позначена на видалення.")
                d_row["variety"] = _view(d_variety)
            # ---- what the card / characteristic already holds
            l_have = [b for b in self.gw.barcode_records(d_card["uuid"]) if (b["variety_uuid"] or "") == s_var]
            l_have += [{"barcode": k, "variety_uuid": s_var, "type": ""} for k, (u, v) in c_ctx.bc_taken.items() if u == d_card["uuid"] and v == s_var]
            if not s_var and not l_have and self.gw.varieties_with_props(d_card["uuid"]):
                d_row["note"] = "Картка має характеристики: штрихкод ставиться самій картці. Для штрихкоду характеристики вкажіть variety_uuid."
            if l_have:
                s_cur = next((b["barcode"] for b in l_have if len(b["barcode"]) == 13 and b["barcode"].isdigit()), l_have[0]["barcode"])
                d_row.update(barcode=s_cur, barcodes=[b["barcode"] for b in l_have])
                if s_bc and s_bc != s_cur:
                    d_row["requested_barcode"] = s_bc
                return _Plan("exists", "Штрихкод уже є: не змінюю.", "exists", d_row)
            # ---- which barcode
            b_gen = not s_bc
            if b_gen:
                s_bc = self._next_barcode(c_ctx)
            else:
                if len(s_bc) != 13 or not s_bc.isdigit():
                    raise ValidationError(f"Штрихкод '{s_bc}': для EAN-13 потрібні рівно 13 цифр.")
                if not ean13_valid(s_bc):
                    raise ValidationError(f"Штрихкод '{s_bc}': невірна контрольна цифра EAN-13 (має бути {ean13_check_digit(s_bc[:12])}).")
                l_who = self.gw.barcode_owners(s_bc)
                if l_who:
                    w = l_who[0]
                    s_where = f"картка {w['owner_code']} «{w['owner_name']}»" + (f", характеристика «{w['variety_name']}»" if w["variety_uuid"] else "")
                    return _Plan.refuse("error", "barcode_taken", f"Штрихкод {s_bc} зайнятий: {s_where}.", **d_row, barcode=s_bc,
                                        taken_by={"code": w["owner_code"], "name": w["owner_name"], "variety_uuid": w["variety_uuid"]})
                if s_bc in c_ctx.bc_taken:
                    return _Plan.refuse("error", "barcode_taken", f"Штрихкод {s_bc} уже призначено іншому рядку цієї пачки.", **d_row, barcode=s_bc)
            c_ctx.bc_taken[s_bc] = (d_card["uuid"], s_var)
            d_row.update(barcode=s_bc, was=None, becomes=s_bc, generated=b_gen, barcode_type="EAN13")
            return _Plan("ok", d_rowIn=d_row, l_changesIn=[{"kind": "barcode", "type": "barcode", "uuid": d_card["uuid"], "variety": s_var, "field": "barcode",
                                                           "old": None, "new": s_bc, "code": d_card["code"], "name": d_card["name"]}])

        def prep(c_ctx, l_it):
            c_ctx.bc_seq, c_ctx.bc_taken = None, {}          # running number (read lazily) and barcode -> (card uuid, variety uuid) of this batch
            prepare(c_ctx, l_it)
        return self._run("set_barcodes", l_itemsIn, b_dryRunIn, plan, prep)

    # ---- application (called from CatalogEditManager) -----------------------------------------
    def _apply_barcode(self, d_chIn: dict) -> None:
        self.gw.add_barcode(d_chIn["uuid"], d_chIn.get("variety", ""), d_chIn["new"])

    def _revert_barcode(self, d_chIn: dict) -> None:
        self.gw.remove_barcode(d_chIn["uuid"], d_chIn.get("variety", ""), d_chIn["new"])

    def _differs_barcode(self, d_eIn: dict) -> str:
        if self.gw.barcode_exists(d_eIn["uuid"], d_eIn.get("variety", ""), d_eIn["new"]):
            return ""
        return f"Штрихкод {d_eIn['new']} цієї картки (характеристики) вже змінили або видалили."
