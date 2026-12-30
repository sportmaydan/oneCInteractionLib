"""COM side of set_barcodes: reading and writing the barcode register (РегистрСведений.Штрихкоды).

The register keeps one record per (Штрихкод, Владелец, ТипШтрихкода, ЕдиницаИзмерения, ХарактеристикаНоменклатуры, СерияНоменклатуры, Качество).
A card without characteristics has an empty ХарактеристикаНоменклатуры; every characteristic has its own record. Internal barcodes of this base are
EAN-13 «200» + a running 9-digit number + the check digit (see `catalog_barcodes`); the type value (enumeration) is copied from an existing EAN-13
record, so no enumeration name has to be guessed."""
from ._com import uuid_of
from .connection import format_com_error
from .errors import NotFoundError, OneCError

_REG = "РегистрСведений.Штрихкоды"


class BarcodeGatewayMixin:
    def _char_ref(self, s_varietyUuidIn: str):
        return self.ref("variety", s_varietyUuidIn) if s_varietyUuidIn else self.c_v8.Catalogs.ХарактеристикиНоменклатуры.EmptyRef()

    # ---- reading ---------------------------------------------------------------
    def cards_by_article(self, l_articlesIn: list) -> dict:
        """article -> [card nodes] (not groups) for cards looked up by article."""
        from .catalog_com import to_node
        d_out = {}
        for i in range(0, len(l_articlesIn), 200):
            for r in self._q(f"SELECT {self._cols('nomenclature')}, Артикул AS Article FROM Справочник.Номенклатура WHERE Артикул В (&A) AND ЭтоГруппа = ЛОЖЬ",
                             {"A": self._array(list(l_articlesIn[i:i + 200]))}):
                d_out.setdefault(str(r.get("Article", "") or "").strip(), []).append(to_node("nomenclature", r))
        return d_out

    def barcode_records(self, s_ownerUuidIn: str) -> list:
        """[{'barcode','variety_uuid','type'}] of a card and all its characteristics."""
        return [{"barcode": str(r["Code"] or "").strip(), "variety_uuid": r["charRef"] or "", "type": str(r.get("Kind", "") or "")} for r in self._q(
            "SELECT Штрихкод AS Code, ХарактеристикаНоменклатуры AS charRef, ПРЕДСТАВЛЕНИЕССЫЛКИ(ТипШтрихкода) AS Kind "
            f"FROM {_REG} WHERE Владелец = &P", {"P": self.ref("nomenclature", s_ownerUuidIn)})]

    def barcode_owners(self, s_barcodeIn: str) -> list:
        """Who holds the barcode: [{'owner_uuid','owner_code','owner_name','variety_uuid','variety_name'}] (empty when it is free)."""
        return [{"owner_uuid": r["ownerRef"] or "", "owner_code": str(r.get("OwnerCode", "") or "").strip(), "owner_name": str(r.get("OwnerName", "") or ""),
                 "variety_uuid": r["charRef"] or "", "variety_name": str(r.get("CharName", "") or "")} for r in self._q(
            "SELECT Владелец AS ownerRef, Владелец.Код AS OwnerCode, Владелец.Наименование AS OwnerName, ХарактеристикаНоменклатуры AS charRef, "
            f"ХарактеристикаНоменклатуры.Наименование AS CharName FROM {_REG} WHERE Штрихкод = &B", {"B": s_barcodeIn})]

    def max_internal_barcode(self, s_prefixIn: str, n_limitIn: int) -> int:
        """Largest running number among the 13-digit barcodes `<prefix><number: 12-len(prefix) digits><check>` whose number is below n_limitIn
        (bigger ones are barcodes of other schemes, e.g. 2001001196271, and do not belong to the running sequence); 0 when there is none."""
        n_digits = 12 - len(s_prefixIn)
        s_upper = s_prefixIn + str(n_limitIn).zfill(n_digits) + "0"
        s_like = s_prefixIn + "_" * (13 - len(s_prefixIn))
        for r in self._q(f'SELECT ПЕРВЫЕ 30 Штрихкод AS Code FROM {_REG} WHERE Штрихкод ПОДОБНО "{s_like}" И Штрихкод < &U '
                         "СГРУППИРОВАТЬ ПО Штрихкод УПОРЯДОЧИТЬ ПО Штрихкод УБЫВ", {"U": s_upper}, 30):
            s = str(r["Code"] or "").strip()
            if len(s) == 13 and s.isdigit() and s.startswith(s_prefixIn):
                n = int(s[len(s_prefixIn):12])
                if n < n_limitIn:
                    return n
        return 0

    def barcode_type_ean13(self):
        """The enumeration value «EAN13» as a COM value, taken from the register: the distinct types are selected together with their presentations and the
        name is compared here (1C does not allow comparing a presentation with text inside a query). None when the register has no EAN-13 record yet."""
        c_query = self.c_v8.NewObject("Query")
        c_query.Text = f"SELECT DISTINCT ТипШтрихкода AS Kind, ПРЕДСТАВЛЕНИЕ(ТипШтрихкода) AS KindName FROM {_REG}"
        c_res = c_query.Execute()
        if c_res is None or c_res.IsEmpty():
            return None
        c_sel = c_res.Select()
        while c_sel.Next():
            if str(self.c_v8.String(c_sel.KindName)).strip().upper() == "EAN13":
                return c_sel.Kind
        return None

    def barcodes_by_cards(self, l_ownerUuidsIn: list) -> dict:
        """owner uuid -> [{'barcode','variety_uuid'}] for get_product."""
        d_out = {}
        for i in range(0, len(l_ownerUuidsIn), 200):
            for r in self._q(f"SELECT Владелец AS ownerRef, Штрихкод AS Code, ХарактеристикаНоменклатуры AS charRef FROM {_REG} WHERE Владелец В (&O)",
                             {"O": self._array([self.ref("nomenclature", u) for u in l_ownerUuidsIn[i:i + 200]])}):
                d_out.setdefault(r["ownerRef"], []).append({"barcode": str(r["Code"] or "").strip(), "variety_uuid": r["charRef"] or ""})
        return d_out

    # ---- writing -----------------------------------------------------------------
    def add_barcode(self, s_ownerUuidIn: str, s_varietyUuidIn: str, s_barcodeIn: str) -> None:
        """Adds one EAN-13 record (unit = the card's storage unit). The barcode must be free: a record of another owner is never overwritten."""
        if self.barcode_owners(s_barcodeIn):
            raise OneCError(f"Штрихкод {s_barcodeIn} уже є в базі: запис не створено.")
        c_kind = self.barcode_type_ean13()
        if c_kind is None:
            raise OneCError("У регістрі «Штрихкоди» немає жодного запису типу EAN13, тип взяти нізвідки. Запис не створено.")
        s_step = "картка"
        try:
            c_card = self.ref("nomenclature", s_ownerUuidIn)
            s_step = "набір записів регістра"
            c_reg = self.c_v8.InformationRegisters.Штрихкоды
            c_set = c_reg.CreateRecordSet()
            c_set.Filter.Штрихкод.Set(s_barcodeIn)
            c_rec = c_set.Add()
            s_step = "заповнення полів запису"
            c_rec.Штрихкод, c_rec.Владелец, c_rec.ТипШтрихкода = s_barcodeIn, c_card, c_kind
            c_rec.ЕдиницаИзмерения = c_card.ЕдиницаХраненияОстатков
            c_rec.ХарактеристикаНоменклатуры = self._char_ref(s_varietyUuidIn)
            # the same fields as the records made by 1C itself: quality «Новый», the series empty (a reference of its own type, not None)
            c_rec.Качество = self._quality_new()
            c_series = self._empty_of("СерииНоменклатуры")
            if c_series is not None:
                c_rec.СерияНоменклатуры = c_series
            s_step = "запис набору"
            c_set.Write(False)          # add without replacing the other records of the register
        except OneCError:
            raise
        except Exception as e:  # noqa: BLE001
            raise OneCError(f"Не вдалося записати штрихкод {s_barcodeIn} (картка {s_ownerUuidIn}, характеристика {s_varietyUuidIn or '—'}), крок «{s_step}»: "
                            f"{self._com_failure(e)}") from e
        if not self.barcode_exists(s_ownerUuidIn, s_varietyUuidIn, s_barcodeIn):
            raise OneCError(f"Штрихкод {s_barcodeIn} записано, але в регістрі «Штрихкоди» його не видно: перевірте вручну.")

    def _com_failure(self, e: Exception) -> str:
        """Full text of a failed 1C call: the COM error plus the messages 1C put in the user message queue."""
        s_why = format_com_error(e, self.conn.s_prog_id)
        l_msgs = self.conn._take_user_messages()
        if l_msgs:
            s_why += " | Повідомлення 1С: " + "; ".join(m for m in l_msgs if m not in s_why)
        return s_why + (f" | {e!r}" if len(s_why) < 60 else "")

    def _quality_new(self):
        """Quality «Новый» (the value every record of the register has): the predefined item, else found by name."""
        c = self.c_v8
        try:
            c_ref = c.Catalogs.Качество.Новый
            if c_ref is not None and not c_ref.IsEmpty():
                return c_ref
        except Exception:  # noqa: BLE001
            pass
        c_ref = c.Catalogs.Качество.FindByDescription("Новый", True)
        if c_ref is None or c_ref.IsEmpty():
            raise OneCError("У довіднику «Якість» не знайдено значення «Новый»: запис штрихкоду зупинено.")
        return c_ref

    def _empty_of(self, s_catalogIn: str):
        try:
            return getattr(self.c_v8.Catalogs, s_catalogIn).EmptyRef()
        except Exception:  # noqa: BLE001
            return None

    def remove_barcode(self, s_ownerUuidIn: str, s_varietyUuidIn: str, s_barcodeIn: str) -> None:
        """Removes the record (barcode, card, characteristic); other records of the same barcode are kept."""
        c_reg = self.c_v8.InformationRegisters.Штрихкоды
        c_set = c_reg.CreateRecordSet()
        c_set.Filter.Штрихкод.Set(s_barcodeIn)
        c_set.Read()
        s_owner, s_char = uuid_of(self.c_v8, self.ref("nomenclature", s_ownerUuidIn)), s_varietyUuidIn or ""
        l_keep, n_hit = [], 0
        for i in range(c_set.Count()):
            c_rec = c_set.Get(i)
            s_o = uuid_of(self.c_v8, c_rec.Владелец)
            s_c = uuid_of(self.c_v8, c_rec.ХарактеристикаНоменклатуры) if not c_rec.ХарактеристикаНоменклатуры.IsEmpty() else ""
            if s_o == s_owner and s_c == s_char:
                n_hit += 1
            else:
                l_keep.append(c_rec)
        if not n_hit:
            raise NotFoundError(f"Запису штрихкоду {s_barcodeIn} для цієї картки (характеристики) не знайдено.")
        l_fields = self._reg_fields("РегистрСведений", "Штрихкоды")
        l_vals = [{f: getattr(c, f) for f in l_fields} for c in l_keep]
        c_set.Clear()
        for d in l_vals:
            c_row = c_set.Add()
            for f, v in d.items():
                setattr(c_row, f, v)
        c_set.Write(True)

    def barcode_exists(self, s_ownerUuidIn: str, s_varietyUuidIn: str, s_barcodeIn: str) -> bool:
        return any(o["owner_uuid"] == s_ownerUuidIn and (o["variety_uuid"] or "") == (s_varietyUuidIn or "") for o in self.barcode_owners(s_barcodeIn))
