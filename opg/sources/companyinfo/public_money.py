"""Адаптер „публични пари": списъкът на длъжниците към НАП и плащанията по СЕБРА.

ДЛЪЖНИЦИ. Досега списъкът по чл. 182, ал. 3, т. 2 от ДОПК се тегли на ръка и се
разчита от текстов файл (opg/sources/nap.py). Тук същият списък се взема с една
заявка. Резултатът е нарочно същият тип — `DebtorList` — за да го запише
съществуващият внос, заедно с воденето на версии: анализът пак сочи към
конкретна публикация и остава възпроизводим.

Две разлики спрямо файла, и двете в наша полза:
    · сумите идват и като точни центове, а не само като форматиран низ
    · датата на публикацията идва от самия източник, а не от заглавен ред

СЕБРА. Колко е платила държавата на дружеството през системата за електронни
бюджетни разплащания. Това е нова категория публични пари до данъчния дълг,
обществените поръчки и финансиранията.

ВНИМАНИЕ ЗА СЕБРА: подаването не носи ЕИК. Свързването с дружеството става по
наименование и `match_type` казва колко е сигурно („exact", „despaced",
„ambiguous"). Затова стойността се пази заедно с начина на съвпадение —
двусмислено съвпадение не бива да влиза в публикация, без да бъде проверено.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from opg.config import settings
from opg.logging_utils import get_logger
from opg.normalize import (
    bgn_to_eur,
    clean_eik,
    is_valid_eik,
    parse_plain_amount,
    safe_int,
    safe_str,
)
from opg.sources.nap import DebtorList, DebtRecord

log = get_logger(__name__)

# Начин на свързване на плащането с дружеството, при който сумата е несигурна.
SEBRA_AMBIGUOUS = 'ambiguous'


# ══════════════════════════════════════════════════════════════════════════════
# ДЛЪЖНИЦИ КЪМ НАП
# ══════════════════════════════════════════════════════════════════════════════
def parse_debtors(payload: dict[str, Any]) -> DebtorList:
    """Разчита отговора на груповата заявка за длъжници.

    Връща същата структура, която дава разчитането на текстовия файл, за да
    може да бъде внесена от същия код.
    """
    result = DebtorList(source_file='справочно API')
    result.list_date = parse_list_date(payload.get('data_current_as_of'))

    for row in payload.get('debtors') or []:
        if not isinstance(row, dict):
            result.skipped += 1
            continue

        eik = clean_eik(row.get('eik'))
        if not is_valid_eik(eik):
            result.skipped += 1
            continue

        amount_eur = _amount(row, 'amount_eur_cents', 'amount')
        amount_bgn = _amount(row, 'amount_bgn_cents', 'amount_bgn')

        if amount_bgn > 0:
            result.has_bgn_amounts = True

        # Ако липсва едната валута, я извеждаме по фиксирания курс — иначе
        # надолу по конвейера остава нула и дружеството минава за незначително.
        if amount_eur <= 0 < amount_bgn:
            amount_eur = bgn_to_eur(amount_bgn)
        elif amount_bgn <= 0 < amount_eur:
            amount_bgn = round(amount_eur * settings.bgn_eur_rate, 2)

        result.records.append(
            DebtRecord(
                eik=eik,
                firm_name=safe_str(row.get('name'))[:512],
                territorial_directorate=safe_str(row.get('td'))[:128],
                amount_bgn=amount_bgn,
                amount_eur=amount_eur,
                listed_on=safe_str(row.get('date_included'))[:32],
            )
        )

    log.info(
        'Получени %d длъжници (%d пропуснати реда), дата на списъка: %s%s',
        len(result.records),
        result.skipped,
        result.list_date or 'неизвестна',
        '' if result.has_bgn_amounts else ' (списъкът е само в евро)',
    )
    if not result.has_bgn_amounts and result.records:
        log.warning(
            'Списъкът не съдържа суми в лева — стойностите в лева са изведени '
            'по фиксирания курс, а не са взети от източника.'
        )
    return result


def _amount(row: dict[str, Any], cents_key: str, text_key: str) -> float:
    """Сумата в центове, ако я има, иначе разчетена от низа.

    Центовете са точни; низът е това, което НАП е отпечатал. Предпочитаме
    центовете и падаме на низа само ако липсват.
    """
    cents = row.get(cents_key)
    if isinstance(cents, int | float) and cents:
        return round(float(cents) / 100, 2)
    return parse_plain_amount(row.get(text_key))


def parse_list_date(value: Any) -> date | None:
    """Датата на публикацията: приема и „31.05.2026", и „2026-05-31".

    Ползва се и от повтарящата се задача, която сравнява датата отсреща с
    датата на внесеното — затова е публична.
    """
    text = safe_str(value)
    if not text:
        return None
    for pattern in ('%d.%m.%Y', '%Y-%m-%d'):
        try:
            return datetime.strptime(text, pattern).date()
        except ValueError:
            continue
    log.warning('Неразпозната дата на списъка: %r', text)
    return None


# ══════════════════════════════════════════════════════════════════════════════
# ПЛАЩАНИЯ ПО СЕБРА
# ══════════════════════════════════════════════════════════════════════════════
@dataclass(slots=True)
class SebraRecord:
    """Колко е получило едно дружество от държавния бюджет."""

    eik: str
    name: str = ''
    total_eur: float = 0.0
    total_bgn: float = 0.0
    payments: int = 0
    first_date: str = ''
    last_date: str = ''
    match_type: str = ''

    @property
    def total_combined_eur(self) -> float:
        """Общата сума в евро.

        Подаването смесва двете валути (плащанията отпреди приемането на еврото
        са в лева), затова лявата част се превалутира по фиксирания курс. Двете
        суми се пазят и поотделно, за да е ясно кое е превалутирано.
        """
        return round(self.total_eur + bgn_to_eur(self.total_bgn), 2)

    @property
    def is_ambiguous(self) -> bool:
        """Свързано ли е плащането с дружеството по несигурно съвпадение."""
        return self.match_type == SEBRA_AMBIGUOUS


def parse_sebra(payload: dict[str, Any]) -> tuple[list[SebraRecord], str]:
    """Разчита груповия отговор за плащанията. Връща (записи, дата на данните)."""
    records: list[SebraRecord] = []
    for row in payload.get('recipients') or []:
        if not isinstance(row, dict):
            continue
        eik = clean_eik(row.get('eik'))
        if not is_valid_eik(eik):
            continue
        records.append(
            SebraRecord(
                eik=eik,
                name=' '.join(safe_str(row.get('name')).split())[:512],
                total_eur=_cents_or_text(row, 'total_eur_cents', 'total_eur'),
                total_bgn=_cents_or_text(row, 'total_bgn_cents', 'total_bgn'),
                payments=safe_int(row.get('payments')),
                first_date=safe_str(row.get('first_date'))[:10],
                last_date=safe_str(row.get('last_date'))[:10],
                match_type=safe_str(row.get('match_type'))[:16],
            )
        )

    ambiguous = sum(1 for r in records if r.is_ambiguous)
    if ambiguous:
        log.warning(
            '%d от %d дружества са свързани с плащане по несигурно съвпадение на '
            'наименованието — проверете ги, преди да ги ползвате в публикация.',
            ambiguous, len(records),
        )
    return records, safe_str(payload.get('data_through'))


def parse_sebra_observation(
    observation: dict[str, Any] | None,
    eik: str = '',
) -> SebraRecord | None:
    """Разчита наблюдението за едно дружество, придружаващо груповата заявка.

    Тук сумите идват само като низове („1234567.89") — груповата заявка към
    /sebra/payments дава и центове. Затова за пълен обход е за предпочитане тя.
    """
    if not observation or observation.get('status') != 'found':
        return None

    identifier = clean_eik(observation.get('identifier')) or clean_eik(eik)
    if not is_valid_eik(identifier):
        return None

    return SebraRecord(
        eik=identifier,
        total_eur=parse_plain_amount(observation.get('total_eur')),
        total_bgn=parse_plain_amount(observation.get('total_bgn')),
        payments=safe_int(observation.get('payments')),
        first_date=safe_str(observation.get('first_date'))[:10],
        last_date=safe_str(observation.get('last_date'))[:10],
        match_type=safe_str(observation.get('match_type'))[:16],
    )


def _cents_or_text(row: dict[str, Any], cents_key: str, text_key: str) -> float:
    cents = row.get(cents_key)
    if isinstance(cents, int | float) and cents:
        return round(float(cents) / 100, 2)
    return parse_plain_amount(row.get(text_key))
