"""Калькулятор «Сколько будет стоить визит к врачу».

Правила — по страницам CMS о No Surprises Act (cms.gov/nosurprises и cms.gov/medical-bill-rights):

* Со страховкой. Доля пациента (cost sharing) — франшиза, копей или процент (coinsurance) от цены
  по тарифу страховой (allowed amount). Пока франшиза не выбрана, платите полную цену или остаток
  франшизы, что меньше. Лимит out-of-pocket ограничивает долю, но не включает доплату врачу вне сети
  (balance bill). В приёмном отделении (ER), на санавиации и у врача вне сети в больнице,
  амбулаторном отделении больницы или хирургическом центре из сети с вас можно взять только долю
  как в сети. Защита у врача вне сети в учреждении из сети пропадает, если вы подписали форму
  notice and consent; в ER её просить нельзя (кроме лечения после стабилизации).
* Без страховки. Good Faith Estimate (письменная оценка) положена, если записались минимум за
  3 рабочих дня или попросили: 3–9 дней — оценку дают в течение 1 рабочего дня, 10 и больше —
  в течение 3 рабочих дней, по просьбе до записи — в течение 3 рабочих дней. В экстренной помощи
  оценки нет. Счёт одного врача или учреждения больше его оценки на $400 и больше можно оспорить
  в течение 120 календарных дней с даты первого счёта; сбор $25, при победе вычитается из долга;
  при мировом соглашении счёт уменьшают минимум на $12,50.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django import forms
from django.utils import timezone

HELP_DESK = "1-800-985-3059"
# Когда правила последний раз сверяли со страницами CMS: lastmod в sitemap. Меняйте при правке правил или текста.
RULES_CHECKED = date(2026, 12, 8)
DISPUTE_THRESHOLD = Decimal("400")
DISPUTE_DAYS = 120
DISPUTE_FEE = Decimal("25")
SETTLEMENT_MIN_CUT = Decimal("12.50")
PROVIDER_ROWS = 4
ROW_PLACEHOLDERS = ["Врач", "Больница или клиника", "Лаборатория", "Ещё один врач"]

CENT = Decimal("0.01")
ZERO = Decimal("0")

IN_NETWORK = "in_network"
EMERGENCY = "emergency"
OON_AT_IN_NETWORK_FACILITY = "oon_facility"
OUT_OF_NETWORK = "out_of_network"

SETTINGS = [
    (IN_NETWORK, "Врач или клиника в сети моей страховки"),
    (EMERGENCY, "Экстренная помощь: приёмное отделение (ER) или санавиация"),
    (OON_AT_IN_NETWORK_FACILITY, "Врач вне сети, но в больнице, её амбулаторном отделении или хирургическом центре из сети"),
    (OUT_OF_NETWORK, "Врач или клиника вне сети (обычный кабинет, не больница)"),
]

COPAY_ONLY = "copay"
DEDUCTIBLE_THEN_COPAY = "deductible_copay"
DEDUCTIBLE_THEN_COINSURANCE = "deductible_coinsurance"

PLAN_RULES = [
    (COPAY_ONLY, "Только копей, франшиза на визит не нужна"),
    (DEDUCTIBLE_THEN_COPAY, "Сначала франшиза, потом копей"),
    (DEDUCTIBLE_THEN_COINSURANCE, "Сначала франшиза, потом процент (coinsurance)"),
]


def money(value) -> str:
    """$1 234,50 — как в гайдах сайта; целые суммы без копеек."""
    value = Decimal(value).quantize(CENT, rounding=ROUND_HALF_UP)
    sign = "−" if value < 0 else ""
    value = abs(value)
    whole, cents = divmod(value, 1)
    text = f"{int(whole):,}".replace(",", " ")
    if cents:
        text += "," + f"{cents:.2f}"[2:]
    return f"{sign}${text}"


def _q(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _money_field(label, help_text="", required=False, **kwargs):
    return forms.DecimalField(
        label=label, help_text=help_text, required=required, min_value=0, max_value=Decimal("10000000"),
        decimal_places=2, max_digits=10,
        widget=forms.NumberInput(attrs={"inputmode": "decimal", "step": "0.01", "min": "0", "placeholder": "0"}),
        **kwargs,
    )


# ---------- Со страховкой ----------

class InsuredForm(forms.Form):
    setting = forms.ChoiceField(label="Где вас лечат", choices=SETTINGS, initial=IN_NETWORK, widget=forms.RadioSelect)
    allowed = _money_field(
        "Цена визита по тарифу страховой (allowed amount)",
        "Её показывает инструмент цен на сайте страховой и Explanation of Benefits прошлых визитов; "
        "можно спросить в клинике цену для вашей страховки.",
        required=True,
    )
    billed = _money_field(
        "Сколько врач берёт без страховки (необязательно)",
        "Нужно для врача вне сети: разницу с тарифом страховой он может выставить вам отдельно.",
    )
    plan_rule = forms.ChoiceField(label="Как ваша страховка оплачивает такой визит", choices=PLAN_RULES,
                                  initial=DEDUCTIBLE_THEN_COPAY, widget=forms.RadioSelect)
    deductible_left = _money_field(
        "Сколько ещё осталось до франшизы (deductible) в этом году",
        "Если франшиза уже выбрана, оставьте 0. Остаток видно в личном кабинете страховой.",
    )
    copay = _money_field("Копей (copay) за визит", "Фиксированная сумма из карточки или описания плана, например $30.")
    coinsurance = forms.DecimalField(
        label="Ваш процент (coinsurance)", help_text="Например, 20 — вы платите 20% цены после франшизы.",
        required=False, min_value=0, max_value=100, decimal_places=2, max_digits=5,
        widget=forms.NumberInput(attrs={"inputmode": "decimal", "step": "1", "min": "0", "max": "100", "placeholder": "20"}),
    )
    oop_left = _money_field(
        "Сколько осталось до лимита out-of-pocket (необязательно)",
        "Больше этой суммы за год страховка с вас не возьмёт — кроме доплат врачам вне сети.",
    )
    consent_signed = forms.BooleanField(
        label="Я подписал(а) форму notice and consent — согласие лечиться вне сети и отказаться от защиты",
        required=False,
    )
    oon_not_covered = forms.BooleanField(label="Моя страховка вообще не платит врачам вне сети", required=False)

    def clean(self):
        data = super().clean()
        rule = data.get("plan_rule")
        if rule in (COPAY_ONLY, DEDUCTIBLE_THEN_COPAY) and data.get("copay") is None:
            self.add_error("copay", "Укажите копей — или выберите вариант с процентом.")
        if rule == DEDUCTIBLE_THEN_COINSURANCE and data.get("coinsurance") is None:
            self.add_error("coinsurance", "Укажите процент — или выберите вариант с копеем.")
        return data


@dataclass
class Line:
    label: str
    amount: Decimal
    note: str = ""


@dataclass
class InsuredResult:
    you_pay: Decimal
    plan_pays: Decimal
    cost_sharing: Decimal
    balance_bill: Decimal
    lines: list[Line]
    protected: bool
    avoided: Decimal  # сколько мог бы доплатить врачу вне сети без закона
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def cost_sharing(allowed: Decimal, rule: str, deductible_left: Decimal, copay: Decimal | None,
                 coinsurance: Decimal | None, oop_left: Decimal | None) -> tuple[Decimal, list[Line]]:
    """Доля пациента в цене allowed по правилам плана (как в примерах CMS)."""
    lines: list[Line] = []
    rest = allowed
    share = ZERO
    if rule in (DEDUCTIBLE_THEN_COPAY, DEDUCTIBLE_THEN_COINSURANCE) and deductible_left > 0:
        part = min(allowed, deductible_left)
        share += part
        rest -= part
        note = ("Франшиза ещё не выбрана — платите полную цену визита."
                if part == allowed else "Остаток франшизы; дальше включается доля по плану.")
        lines.append(Line("Франшиза (deductible)", part, note))
    if rest > 0:
        if rule == DEDUCTIBLE_THEN_COINSURANCE:
            part = _q(rest * (coinsurance or ZERO) / 100)
            lines.append(Line(f"Coinsurance {coinsurance.normalize():f}% от {money(rest)}", part))
        else:
            part = min(copay or ZERO, rest)
            lines.append(Line("Копей (copay)", part))
        share += part
    if oop_left is not None and share > oop_left:
        lines.append(Line("Срезано лимитом out-of-pocket", oop_left - share,
                          "До лимита на год оставалось меньше — остальное платит страховая."))
        share = oop_left
    return _q(share), lines


def calculate_insured(data: dict) -> InsuredResult:
    setting = data["setting"]
    allowed = data["allowed"]
    billed = data.get("billed")
    consent = bool(data.get("consent_signed"))
    notes: list[str] = []
    warnings: list[str] = []

    protected = setting == EMERGENCY or (setting == OON_AT_IN_NETWORK_FACILITY and not consent)
    over_allowed = max((billed or ZERO) - allowed, ZERO)

    if setting == OUT_OF_NETWORK and data.get("oon_not_covered"):
        total = _q(billed if billed else allowed)
        lines = [Line("Полная цена врача: страховка вне сети не платит", total)]
        if not billed:
            warnings.append("Вы не указали цену врача без страховки — посчитали по тарифу страховой. "
                            "Спросите в клинике цену для тех, кто платит сам (self-pay), она может быть выше.")
        notes.append("Без страховки вы вправе попросить письменную оценку стоимости (Good Faith Estimate) — "
                     "переключитесь на вкладку «Без страховки».")
        return InsuredResult(total, ZERO, ZERO, ZERO, lines, False, ZERO, notes, warnings)

    share, lines = cost_sharing(allowed, data["plan_rule"], data.get("deductible_left") or ZERO,
                                data.get("copay"), data.get("coinsurance"), data.get("oop_left"))
    balance = ZERO
    avoided = ZERO
    if protected:
        avoided = _q(over_allowed)
        notes.append("Защита No Surprises Act: с вас можно взять только долю, как у врача в сети "
                     f"({money(share)} в этом расчёте). Разницу с ценой врача ему доплачивает страховая, а не вы.")
        if setting == EMERGENCY:
            notes.append("Считайте франшизу, копей и процент по условиям для врачей в сети — даже если "
                         "больница и врачи ER вне сети.")
            if consent:
                warnings.append("В приёмном отделении просить подписать отказ от защиты (notice and consent) "
                                "не имеют права. Исключение — лечение после стабилизации, если вы можете сами "
                                "добраться до врача в сети и в состоянии дать согласие.")
            warnings.append("Наземная скорая помощь под эту защиту не попадает: она может выставить счёт вне сети.")
        else:
            notes.append("Используйте франшизу, копей и процент для врачей в сети. Анестезиологи, радиологи, "
                         "патологи, лаборатории, ассистенты хирурга и госпиталисты вообще не вправе просить "
                         "вас отказаться от этой защиты.")
    elif setting in (OUT_OF_NETWORK, OON_AT_IN_NETWORK_FACILITY):
        balance = _q(over_allowed)
        if balance:
            lines.append(Line("Доплата врачу вне сети (balance bill)", balance,
                              "Разница между ценой врача и тарифом страховой; в лимит out-of-pocket не входит."))
        elif not billed:
            warnings.append("Вы не указали цену врача без страховки. Врач вне сети может выставить разницу "
                            "между своей ценой и тарифом страховой — спросите цену заранее.")
        notes.append("Для врача вне сети берите франшизу, копей и процент из условий вне сети: "
                     "обычно они выше, а франшиза отдельная.")
        if setting == OON_AT_IN_NETWORK_FACILITY:
            notes.append("Вы подписали отказ от защиты, поэтому платите как вне сети. Подписывать его было "
                         "необязательно: без подписи вам могли предложить врача в сети или перенести лечение.")
        else:
            notes.append("В обычном кабинете вне сети No Surprises Act не защищает — дешевле найти врача в сети.")
    else:
        notes.append("Врач в сети не имеет права выставлять вам разницу между своей ценой и тарифом страховой.")

    if data["plan_rule"] != COPAY_ONLY and (data.get("deductible_left") or ZERO) > 0:
        notes.append("Счёт на всю сумму, пока не выбрана франшиза, — это не нарушение No Surprises Act.")

    you_pay = _q(share + balance)
    plan_pays = _q(max(allowed - share, ZERO))
    return InsuredResult(you_pay, plan_pays, share, balance, lines, protected, avoided, notes, warnings)


# ---------- Без страховки ----------

class SelfPayForm(forms.Form):
    emergency = forms.BooleanField(label="Это экстренная помощь (приёмное отделение, ER)", required=False)
    days_ahead = forms.IntegerField(
        label="За сколько рабочих дней до визита вы записываетесь", required=False, min_value=0, max_value=365,
        help_text="Считайте только будни, с понедельника по пятницу. Оставьте пустым, если ещё не записались.",
        widget=forms.NumberInput(attrs={"inputmode": "numeric", "min": "0", "placeholder": "например, 5"}),
    )
    bill_date = forms.DateField(
        label="Дата первого счёта (если счёт уже пришёл)", required=False,
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"), input_formats=["%Y-%m-%d"],
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for i in range(1, PROVIDER_ROWS + 1):
            self.fields[f"name_{i}"] = forms.CharField(
                label="Кто", required=False, max_length=60,
                widget=forms.TextInput(attrs={"placeholder": ROW_PLACEHOLDERS[i - 1]}),
            )
            self.fields[f"estimate_{i}"] = _money_field("По оценке")
            self.fields[f"bill_{i}"] = _money_field("В счёте")

    def rows(self):
        """Строки таблицы для шаблона: (номер, поле «кто», оценка, счёт)."""
        return [(i, self[f"name_{i}"], self[f"estimate_{i}"], self[f"bill_{i}"]) for i in range(1, PROVIDER_ROWS + 1)]


@dataclass
class ProviderRow:
    name: str
    estimate: Decimal | None
    bill: Decimal | None
    over: Decimal | None = None
    disputable: bool = False
    note: str = ""


@dataclass
class SelfPayResult:
    rows: list[ProviderRow]
    estimate_total: Decimal
    bill_total: Decimal
    gfe: str  # когда положена оценка
    gfe_ok: bool
    any_disputable: bool
    deadline: date | None
    days_left: int | None
    notes: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def gfe_timing(days_ahead: int | None, emergency: bool) -> tuple[str, bool]:
    if emergency:
        return ("В экстренной помощи оценку стоимости не дают. После лечения просите подробный счёт "
                "и подавайте заявку на финансовую помощь больницы."), False
    if days_ahead is None:
        return ("Попросите оценку (Good Faith Estimate) ещё до записи: клиника обязана дать её "
                "в течение 3 рабочих дней. Слова «Good Faith» говорить не обязательно."), True
    if days_ahead < 3:
        return ("При записи менее чем за 3 рабочих дня оценка автоматически не положена. Попросите "
                "её сами — без письменной оценки потом не получится оспорить счёт."), False
    if days_ahead < 10:
        return "Вы записываетесь за 3–9 рабочих дней: оценку должны дать в течение 1 рабочего дня.", True
    return "Вы записываетесь за 10 и больше рабочих дней: оценку должны дать в течение 3 рабочих дней.", True


def calculate_self_pay(data: dict, today: date | None = None) -> SelfPayResult:
    today = today or timezone.localdate()
    emergency = bool(data.get("emergency"))
    gfe, gfe_ok = gfe_timing(data.get("days_ahead"), emergency)
    rows: list[ProviderRow] = []
    notes: list[str] = []
    warnings: list[str] = []
    for i in range(1, PROVIDER_ROWS + 1):
        estimate, bill = data.get(f"estimate_{i}"), data.get(f"bill_{i}")
        if estimate is None and bill is None:
            continue
        row = ProviderRow((data.get(f"name_{i}") or "").strip() or ROW_PLACEHOLDERS[i - 1], estimate, bill)
        if estimate is not None and bill is not None:
            row.over = _q(bill - estimate)
            row.disputable = row.over >= DISPUTE_THRESHOLD
            if row.disputable:
                row.note = f"Счёт больше оценки на {money(row.over)} — можно оспорить."
            elif row.over > 0:
                row.note = (f"Больше оценки на {money(row.over)}, но до порога {money(DISPUTE_THRESHOLD)} "
                            "не дотягивает: оспорить через CMS нельзя. Попросите подробный счёт и скидку.")
            else:
                row.note = "Счёт не больше оценки."
        elif bill is not None:
            row.note = ("Без письменной оценки спор через CMS невозможен. Если оценку должны были дать, "
                        f"а не дали, — жалоба по телефону {HELP_DESK}.")
        rows.append(row)

    estimate_total = _q(sum((r.estimate for r in rows if r.estimate is not None), ZERO))
    bill_total = _q(sum((r.bill for r in rows if r.bill is not None), ZERO))
    any_disputable = any(r.disputable for r in rows)

    deadline = days_left = None
    if data.get("bill_date"):
        deadline = data["bill_date"] + timedelta(days=DISPUTE_DAYS)
        days_left = (deadline - today).days
        if data["bill_date"] > today:
            warnings.append("Дата счёта в будущем — проверьте её.")
        elif any_disputable and days_left < 0:
            warnings.append("120 дней с даты первого счёта уже прошли: спор через CMS открыть нельзя. "
                            "Остаются переговоры с клиникой, финансовая помощь и жалоба.")

    if any_disputable:
        notes.append(f"Сбор за спор — {money(DISPUTE_FEE)}, его не возвращают; если решат в вашу пользу, "
                     "эти деньги вычтут из суммы, которую вы должны врачу.")
        notes.append("Пока идёт спор, клиника не может передать счёт коллекторам, брать пени за просрочку "
                     "и как-то наказывать вас за спор. Итоговая сумма от спора не вырастет.")
        notes.append(f"Если договоритесь с клиникой сами, она обязана уменьшить счёт минимум на {money(SETTLEMENT_MIN_CUT)}.")
    if len(rows) > 1:
        notes.append("Оценка выдаётся отдельно каждым врачом и учреждением. Порог $400 считается по каждому "
                     "из них, а не по сумме всех счетов.")
    if rows and all(r.bill is None for r in rows):
        notes.append("В оценку не входит то, что назначат отдельно (анализы перед операцией, физиотерапия после) "
                     "или что врач не мог предвидеть. Просите оценку у каждого, кто будет участвовать.")
    return SelfPayResult(rows, estimate_total, bill_total, gfe, gfe_ok, any_disputable, deadline, days_left,
                         notes, warnings)
