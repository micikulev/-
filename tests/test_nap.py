"""Тестове на разчитането на списъка на длъжниците.

Важното тук е разпознаването на публикациите само в евро. От 2026 г. насетне
редът „Сума на задължения в лева" го няма и наивното разчитане оставя нула в
колоната за лева — при което дружество с милионен дълг се класифицира като
финансово незначително.
"""
from __future__ import annotations

from datetime import date

import pytest

from opg.sources.nap import parse_debtors_file

СТАР_ФОРМАТ = """\
СПИСЪК НА ДЛЪЖНИЦИТЕ - ТД СОФИЯ КЪМ 31.12.2024 Г.
Име на ТД: ТД на НАП София
Наименование: ФИРМА ЕООД
ЕИК: 131086308
Сума на задължения в лева: 1,234,567.89
Сума на задължения в евро: 631,220.15
Дата, през която длъжника е добавен в списъка: 15.03.2024
"""

НОВ_ФОРМАТ = """\
СПИСЪК НА ДЛЪЖНИЦИТЕ С НЕУРЕДЕНИ ПУБЛИЧНИ ЗАДЪЛЖЕНИЯ - ТД БУРГАС КЪМ 31.05.2026 Г.
Име на ТД: БУРГАС
Наименование: ГАРАНТ РЕСУРС ЕООД
ЕИК: 203338831
Сума на задължения в евро: 29,524.71
Дата, през която длъжника е добавен в списъка: 21.3.2023

Име на ТД: БУРГАС
Наименование: МАКМАР 7 ЕООД
ЕИК: 205618312
Сума на задължения в евро: 15,144.38
Дата, през която длъжника е добавен в списъка: 21.3.2023
"""


def _write(tmp_path, content: str):
    path = tmp_path / 'dlazhnici.txt'
    path.write_text(content, encoding='utf-8')
    return path


class TestСтарФормат:
    def test_чете_и_двете_валути(self, tmp_path):
        result = parse_debtors_file(_write(tmp_path, СТАР_ФОРМАТ))
        record = result.records[0]
        assert record.eik == '131086308'
        assert record.amount_bgn == pytest.approx(1_234_567.89)
        assert record.amount_eur == pytest.approx(631_220.15)
        assert result.has_bgn_amounts is True

    def test_разпознава_датата_на_списъка(self, tmp_path):
        result = parse_debtors_file(_write(tmp_path, СТАР_ФОРМАТ))
        assert result.list_date == date(2024, 12, 31)


class TestНовФорматСамоВЕвро:
    def test_отбелязва_липсата_на_лева(self, tmp_path):
        result = parse_debtors_file(_write(tmp_path, НОВ_ФОРМАТ))
        assert result.has_bgn_amounts is False

    def test_левовата_сума_се_извежда_по_курса(self, tmp_path):
        """Не оставяме нула — иначе дългът изчезва от класификацията."""
        result = parse_debtors_file(_write(tmp_path, НОВ_ФОРМАТ))
        record = result.records[0]
        assert record.amount_eur == pytest.approx(29_524.71)
        assert record.amount_bgn == pytest.approx(29_524.71 * 1.95583, abs=0.01)

    def test_чете_всички_блокове(self, tmp_path):
        result = parse_debtors_file(_write(tmp_path, НОВ_ФОРМАТ))
        assert len(result.records) == 2
        assert {r.eik for r in result.records} == {'203338831', '205618312'}

    def test_взима_най_късната_дата(self, tmp_path):
        result = parse_debtors_file(_write(tmp_path, НОВ_ФОРМАТ))
        assert result.list_date == date(2026, 5, 31)


class TestНевалидниЗаписи:
    def test_блоковете_без_валиден_еик_се_пропускат(self, tmp_path):
        content = (
            'Име на ТД: СОФИЯ\n'
            'Наименование: БЕЗ ЕИК\n'
            'ЕИК: 123\n'
            'Сума на задължения в евро: 100.00\n'
        )
        result = parse_debtors_file(_write(tmp_path, content))
        assert result.records == []
        assert result.skipped == 1
