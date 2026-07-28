"""Нормализация на имена, идентификатори, статуси и парични суми.

Тук е събрана логиката, която в старите скриптове беше преписана по три-четири
пъти с малки разлики. Разликите бяха източник на грешки: щом две копия на
norm_name се разминат, едно и също лице се раздвоява в мрежата и връзките му
изчезват.
"""
from __future__ import annotations

import math
import re
from typing import Any

from opg.config import settings
from opg.constants import (
    EDGE_FINANCIAL,
    EDGE_MIXED,
    EDGE_STRUCTURAL,
    GRANT_CURRENCY_RATES,
    GROUP_ACTIVE,
    GROUP_KEY,
    GROUP_MEMBER,
    GROUP_ORGANIZER,
    INACTIVE_KEYWORDS,
    INSTITUTION_KEYWORDS,
    STATE_EIK_RE,
    STATUS_ACTIVE,
    STATUS_MAP,
)

_NULLISH = frozenset({'nan', 'none', 'null', '<na>', 'nat', ''})


# ── Скаларни стойности ───────────────────────────────────────────────────────
def safe_str(value: Any, default: str = '') -> str:
    """Текст без празните представяния, които идват от pandas и Excel."""
    if value is None:
        return default
    if isinstance(value, float) and math.isnan(value):
        return default
    text = str(value).strip()
    return default if text.lower() in _NULLISH else text


def safe_float(value: Any, default: float = 0.0) -> float:
    """Число или default. Никога не хвърля — входът идва от чужди таблици."""
    if value is None:
        return default
    try:
        number = float(value)
    except (TypeError, ValueError):
        return default
    return default if math.isnan(number) or math.isinf(number) else number


def safe_int(value: Any, default: int = 0) -> int:
    """Цяло число или default. Търпи '5.0' и ' 5 '."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


# ── Идентификатори ───────────────────────────────────────────────────────────
def norm_name(name: Any) -> str:
    """ГЛАВНИ БУКВИ без излишни интервали.

    data.txt идва от Сиела и е с главни букви, gestapo връща имената с малки.
    Без нормализация „ИВАН ПЕТРОВ ГЕОРГИЕВ" и „Иван Петров Георгиев" са
    различни хора — ЕГН-то се губи и лицето се раздвоява в мрежата.
    """
    return ' '.join(safe_str(name).upper().split())


def norm_pid(person_id: Any) -> str:
    """Нормализира person_id: „3217486.0" → „3217486".

    Excel превръща числовите колони във float и връща id-тата с .0 накрая.
    """
    pid = safe_str(person_id)
    return pid.split('.', 1)[0] if '.' in pid else pid


def clean_eik(value: Any) -> str:
    """ЕИК като текст, без .0 от Excel и без интервали."""
    eik = safe_str(value)
    if eik.endswith('.0'):
        eik = eik[:-2]
    return eik.strip()


def is_valid_eik(eik: Any) -> bool:
    """ЕИК е 9 или 13 цифри. По-къси стойности са грешка при разчитането."""
    value = clean_eik(eik)
    return value.isdigit() and len(value) in (9, 13)


def is_valid_egn(egn: Any) -> bool:
    """ЕГН е точно 10 цифри."""
    value = safe_str(egn)
    return value.isdigit() and len(value) == 10


def is_state_eik(eik: Any) -> bool:
    """ЕИК на държавна структура, община, партия или НПО започва с 000."""
    return bool(STATE_EIK_RE.match(clean_eik(eik)))


# ── Фирми ────────────────────────────────────────────────────────────────────
_STATUS_SUFFIX_RE = re.compile(
    r',\s*(?:' + '|'.join(map(re.escape, STATUS_MAP)) + r')\b',
    re.IGNORECASE,
)


def clean_firm_name(name: Any) -> str:
    """Маха залепения статус от наименованието.

    Редът в справката често е „ФИРМА ЕООД, заличен, ЕИК: 123456789".
    Разделянето по ЕИК оставя статуса в името, а правилото „по-дългото име
    печели" после предпочита точно замърсения вариант.
    """
    text = _STATUS_SUFFIX_RE.split(safe_str(name))[0]
    return ' '.join(text.split()).strip(' ,')


def is_placeholder_name(name: Any, eik: Any = '') -> bool:
    """Дали „наименованието" всъщност липсва.

    Източниците понякога попълват ЕИК-а на мястото на наименованието. Девет
    цифри са по-дълги от кратко истинско име („СФ-БТ") и правилото „по-дългото
    печели" предпочиташе завинаги запушалката: дружеството оставаше в изнесените
    файлове с номер вместо име, макар регистърът да го знае.
    """
    text = safe_str(name)
    if not text:
        return True
    if text.isdigit():
        return True
    cleaned_eik = clean_eik(eik)
    return bool(cleaned_eik) and text == cleaned_eik


def detect_status(text: Any) -> str:
    """Разпознава статуса по ключова дума. По подразбиране — действащ."""
    lowered = safe_str(text).lower()
    for keyword, status in STATUS_MAP.items():
        if keyword in lowered:
            return status
    return STATUS_ACTIVE


def is_inactive(status: Any) -> bool:
    """Дали дружеството е заличено, в ликвидация, несъстоятелност и т.н."""
    lowered = safe_str(status).lower()
    return any(keyword in lowered for keyword in INACTIVE_KEYWORDS)


def is_institution(name: Any, eik: Any = '') -> bool:
    """Публична институция ли е — по наименование или по ЕИК с 000."""
    upper = safe_str(name).upper()
    if any(keyword in upper for keyword in INSTITUTION_KEYWORDS):
        return True
    return is_state_eik(eik)


# ── Класификация в мрежата ───────────────────────────────────────────────────
def person_group(firm_count: int) -> str:
    """Групата на лицето по брой участия.

    Групите са описателни, не оценъчни. „Организатор" значи единствено, че
    лицето фигурира в най-много дружества — нищо повече.
    """
    if firm_count >= settings.group_organizer:
        return GROUP_ORGANIZER
    if firm_count >= settings.group_key:
        return GROUP_KEY
    if firm_count >= settings.group_active:
        return GROUP_ACTIVE
    return GROUP_MEMBER


def edge_type(financial_firms: int, total_firms: int) -> str:
    """Тип на връзката според това какви са общите дружества."""
    if total_firms == 0 or financial_firms == 0:
        return EDGE_STRUCTURAL
    if financial_firms == total_firms:
        return EDGE_FINANCIAL
    return EDGE_MIXED


# ── Парични суми ─────────────────────────────────────────────────────────────
_MONEY_RE = re.compile(
    r'([\d\s]+(?:[,.]\d+)?)\s*(лв\.?|eur|€|usd|bgn)',
    re.IGNORECASE,
)

# Кирилски букви, с които източникът понякога изписва EUR/USD.
_CYRILLIC_FIX = str.maketrans({
    '\xa0': ' ',
    'Е': 'E',   # кирилско Е
    'У': 'U',   # кирилско У
    'Р': 'R',   # кирилско Р
    'С': 'C',   # кирилско С
})


def parse_money_eur(text: Any) -> float:
    """Превръща парична стойност в евро.

    Обработва „17 279,00 лв", „145 015,00 EUR", „25 501,00 USD",
    „69 050 лв" без десетични, кирилско Е в EUR и неразривни интервали.
    """
    raw = safe_str(text)
    if not raw:
        return 0.0
    raw = raw.translate(_CYRILLIC_FIX).strip()
    match = _MONEY_RE.search(raw)
    if not match:
        return 0.0
    number_text = match.group(1).replace(' ', '').replace(',', '.')
    currency = match.group(2).strip().lower().rstrip('.')
    try:
        amount = float(number_text)
    except ValueError:
        return 0.0
    rate = GRANT_CURRENCY_RATES.get(currency, 1.0)
    return round(amount * rate, 2)


def parse_plain_amount(text: Any) -> float:
    """Число от списъка на НАП: „1,234,567.89" → 1234567.89."""
    raw = safe_str(text).replace(',', '').replace(' ', '').replace('\xa0', '')
    try:
        return float(raw)
    except ValueError:
        return 0.0


_SIGMA_AMOUNT_RE = re.compile(
    r'([\d\s,.]+)\s*(млн|хил|млрд)?\.?\s*€',
    re.IGNORECASE,
)

_SIGMA_MULTIPLIERS = {'млрд': 1_000_000_000, 'млн': 1_000_000, 'хил': 1_000}


def parse_sigma_amount(text: Any) -> float | None:
    """Сума от sigma.midt.bg — там числата идват съкратени („12,3 млн €")."""
    raw = safe_str(text).replace('\xa0', ' ')
    if not raw:
        return None
    match = _SIGMA_AMOUNT_RE.search(raw)
    if not match:
        return None
    number_text = match.group(1).replace(' ', '').replace(',', '.')
    try:
        amount = float(number_text)
    except ValueError:
        return None
    unit = (match.group(2) or '').lower()
    for key, multiplier in _SIGMA_MULTIPLIERS.items():
        if key in unit:
            return round(amount * multiplier, 2)
    return round(amount, 2)


def bgn_to_eur(amount_bgn: float) -> float:
    """Превалутиране по неотменимо фиксирания курс."""
    return round(safe_float(amount_bgn) / settings.bgn_eur_rate, 2)
