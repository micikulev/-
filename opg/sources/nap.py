"""Разчитане на списъка на длъжниците към НАП.

Списъкът по чл. 182, ал. 3, т. 2 от ДОПК се тегли на ръка и се обновява на
няколко месеца. Актуалността му определя актуалността на целия анализ — стар
списък означава дълг, който може отдавна да е погасен.

Форматът е блокове, разделени с празен ред:

    Име на ТД: БУРГАС
    Наименование: ФИРМА ЕООД
    ЕИК: 203338831
    Сума на задължения в евро: 29,524.71
    Дата, през която длъжника е добавен в списъка: 21.3.2023

ВАЖНО ЗА ФОРМАТА: публикациите от 2026 г. насетне съдържат само сума в евро.
Редът „Сума на задължения в лева" изчезна. Затова тук се отчита изрично дали
списъкът изобщо носи суми в лева — анализът не бива да смята липсващата сума
за нула и да отписва дружеството като „без финансово значение".
"""
from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from opg.logging_utils import get_logger
from opg.normalize import bgn_to_eur, is_valid_eik, parse_plain_amount, safe_str

log = get_logger(__name__)

FIELD_TD = 'Име на ТД'
FIELD_NAME = 'Наименование'
FIELD_EIK = 'ЕИК'
FIELD_BGN = 'Сума на задължения в лева'
FIELD_EUR = 'Сума на задължения в евро'
FIELD_DATE = 'Дата, през която длъжника е добавен в списъка'

# „... КЪМ 31.05.2026 Г." в заглавния ред на всяка териториална дирекция.
_LIST_DATE_RE = re.compile(r'КЪМ\s+(\d{1,2})\.(\d{1,2})\.(\d{4})', re.IGNORECASE)


@dataclass(slots=True)
class DebtRecord:
    """Един длъжник от списъка."""

    eik: str
    firm_name: str
    territorial_directorate: str
    amount_bgn: float
    amount_eur: float
    listed_on: str


@dataclass(slots=True)
class DebtorList:
    """Разчетена публикация на списъка."""

    records: list[DebtRecord] = field(default_factory=list)
    list_date: date | None = None
    skipped: int = 0
    has_bgn_amounts: bool = False
    source_file: str = ''

    @property
    def label(self) -> str:
        """Човешко име за публикацията."""
        if self.list_date:
            return f'Списък на НАП към {self.list_date.strftime("%d.%m.%Y")}'
        return f'Списък на НАП ({self.source_file or "без дата"})'

    @property
    def total_eur(self) -> float:
        return round(sum(r.amount_eur for r in self.records), 2)


def _iter_blocks(path: Path) -> Iterator[list[str]]:
    """Чете файла блок по блок, без да го държи целия в паметта.

    Файлът е около 30 MB и в контейнер с ограничена памет това има значение.
    """
    block: list[str] = []
    with path.open('r', encoding='utf-8', errors='replace') as handle:
        for line in handle:
            stripped = line.strip()
            if stripped:
                block.append(stripped)
            elif block:
                yield block
                block = []
    if block:
        yield block


def parse_debtors_file(path: Path) -> DebtorList:
    """Разчита целия файл до списък от длъжници."""
    result = DebtorList(source_file=path.name)

    for block in _iter_blocks(path):
        fields: dict[str, str] = {}
        for line in block:
            if date_match := _LIST_DATE_RE.search(line):
                day, month, year = (int(g) for g in date_match.groups())
                try:
                    candidate = date(year, month, day)
                except ValueError:
                    candidate = None
                # Пазим най-късната дата — файлът е сбор от всички дирекции.
                if candidate and (result.list_date is None or candidate > result.list_date):
                    result.list_date = candidate
            if ':' in line:
                key, _, value = line.partition(':')
                fields[key.strip()] = value.strip()

        eik = safe_str(fields.get(FIELD_EIK))
        if not is_valid_eik(eik):
            result.skipped += 1
            continue

        raw_bgn = fields.get(FIELD_BGN)
        amount_bgn = parse_plain_amount(raw_bgn)
        amount_eur = parse_plain_amount(fields.get(FIELD_EUR))

        if raw_bgn is not None and amount_bgn > 0:
            result.has_bgn_amounts = True

        # Ако липсва едната валута, я извеждаме по фиксирания курс, за да не
        # излиза нула надолу по конвейера.
        if amount_eur <= 0 < amount_bgn:
            amount_eur = bgn_to_eur(amount_bgn)
        elif amount_bgn <= 0 < amount_eur:
            amount_bgn = round(amount_eur * _bgn_rate(), 2)

        result.records.append(
            DebtRecord(
                eik=eik,
                firm_name=safe_str(fields.get(FIELD_NAME))[:512],
                territorial_directorate=safe_str(fields.get(FIELD_TD))[:128],
                amount_bgn=amount_bgn,
                amount_eur=amount_eur,
                listed_on=safe_str(fields.get(FIELD_DATE))[:32],
            )
        )

    log.info(
        'Разчетен %s: %d длъжници, %d пропуснати блока, дата на списъка: %s%s',
        path.name,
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


def _bgn_rate() -> float:
    from opg.config import settings

    return settings.bgn_eur_rate
