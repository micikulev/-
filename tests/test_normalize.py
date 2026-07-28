"""Тестове на нормализацията.

Тези функции са в основата на разпознаването на лицата. Ако norm_name се
промени, едно и също лице се раздвоява и връзките му изчезват от мрежата —
без нито едно съобщение за грешка. Затова се проверяват изрично.
"""
from __future__ import annotations

import pytest

from opg.normalize import (
    bgn_to_eur,
    clean_eik,
    clean_firm_name,
    detect_status,
    edge_type,
    is_inactive,
    is_institution,
    is_placeholder_name,
    is_state_eik,
    is_valid_egn,
    is_valid_eik,
    norm_name,
    norm_pid,
    parse_money_eur,
    parse_plain_amount,
    parse_sigma_amount,
    person_group,
    safe_float,
    safe_str,
)


class TestSafeValues:
    @pytest.mark.parametrize('value', [None, float('nan'), 'nan', 'None', '<NA>', '  '])
    def test_празните_представяния_дават_подразбиране(self, value):
        assert safe_str(value) == ''

    def test_запазва_смисления_текст(self):
        assert safe_str('  ФИРМА ЕООД  ') == 'ФИРМА ЕООД'

    @pytest.mark.parametrize('value', [None, 'глупости', float('nan'), float('inf')])
    def test_safe_float_не_хвърля(self, value):
        assert safe_float(value) == 0.0

    def test_safe_float_чете_числа_като_текст(self):
        assert safe_float('123.45') == 123.45


class TestИмена:
    def test_сиела_и_gestapo_дават_един_ключ(self):
        """Точно това съпоставяне свързва ЕГН с person_id."""
        assert norm_name('ИВАН ПЕТРОВ ГЕОРГИЕВ') == norm_name('Иван Петров Георгиев')

    def test_излишните_интервали_не_се_броят(self):
        assert norm_name('  Иван   Петров ') == 'ИВАН ПЕТРОВ'

    def test_person_id_се_чисти_от_excel_плаващата_точка(self):
        assert norm_pid('3217486.0') == '3217486'
        assert norm_pid('3217486') == '3217486'


class TestИдентификатори:
    def test_еик_се_чисти_от_плаваща_точка(self):
        assert clean_eik('131086308.0') == '131086308'

    @pytest.mark.parametrize('eik,valid', [
        ('131086308', True),      # 9 цифри
        ('1310863080123', True),  # 13 цифри
        ('12345', False),
        ('абвгдеежз', False),
    ])
    def test_валидност_на_еик(self, eik, valid):
        assert is_valid_eik(eik) is valid

    def test_егн_е_точно_десет_цифри(self):
        assert is_valid_egn('7403127803')
        assert not is_valid_egn('740312780')

    def test_държавен_еик_започва_с_000(self):
        assert is_state_eik('000696327')
        assert not is_state_eik('131086308')


class TestФирми:
    def test_статусът_се_маха_от_наименованието(self):
        """Иначе правилото „по-дългото име печели" избира замърсения вариант."""
        assert clean_firm_name('ФИРМА ЕООД, заличен') == 'ФИРМА ЕООД'

    def test_наименованието_без_статус_остава_същото(self):
        assert clean_firm_name('СФ-БТ ООД') == 'СФ-БТ ООД'

    def test_еик_на_мястото_на_името_е_запушалка(self):
        """Девет цифри са по-дълги от „СФ-БТ" и печелеха завинаги.

        Дружеството оставаше в изнесените файлове с номер вместо име, макар
        регистърът да го знае.
        """
        assert is_placeholder_name('204464644', '204464644')
        assert is_placeholder_name('204464644')
        assert is_placeholder_name('')
        assert not is_placeholder_name('СФ-БТ', '204464644')

    def test_разпознава_статуса(self):
        assert detect_status('ФИРМА, Статус: Заличен') == 'заличен търговец'
        assert detect_status('ФИРМА, Статус: Действащ') == 'развиващ дейност'

    @pytest.mark.parametrize('status,inactive', [
        ('заличен търговец', True),
        ('в ликвидация', True),
        ('в несъстоятелност', True),
        ('развиващ дейност', False),
    ])
    def test_неактивност(self, status, inactive):
        assert is_inactive(status) is inactive

    def test_институциите_се_разпознават(self):
        assert is_institution('ОБЩИНА СОФИЯ', '000696327')
        assert is_institution('МБАЛ СВЕТА АННА', '831605806')
        assert not is_institution('КОРИНА БГ ЕООД', '131086308')


class TestКласификация:
    @pytest.mark.parametrize('count,group', [
        (25, 'Организатор'),
        (20, 'Организатор'),
        (10, 'Ключов'),
        (5, 'Активен'),
        (3, 'Участник'),
    ])
    def test_групи_по_брой_участия(self, count, group):
        assert person_group(count) == group

    @pytest.mark.parametrize('financial,total,expected', [
        (3, 3, 'Финансова'),
        (0, 3, 'Структурна'),
        (1, 3, 'Смесена'),
        (0, 0, 'Структурна'),
    ])
    def test_тип_на_връзката(self, financial, total, expected):
        assert edge_type(financial, total) == expected


class TestПариЧниСуми:
    @pytest.mark.parametrize('text,expected', [
        ('145 015,00 EUR', 145015.00),
        ('145 015,00 €', 145015.00),
        ('69 050 лв', 35304.70),   # 69050 / 1.95583
        ('', 0.0),
        ('без сума', 0.0),
    ])
    def test_превалутиране_към_евро(self, text, expected):
        assert parse_money_eur(text) == pytest.approx(expected, abs=0.01)

    def test_кирилското_е_в_eur_се_разпознава(self):
        """Източникът понякога изписва EUR с кирилско Е."""
        assert parse_money_eur('1 000,00 ЕUR') == pytest.approx(1000.0)

    def test_неразривният_интервал_не_чупи_числото(self):
        assert parse_money_eur('17\xa0279,00 лв') == pytest.approx(8834.61, abs=0.01)

    def test_сумите_на_нап_са_с_разделител_за_хиляди(self):
        assert parse_plain_amount('1,234,567.89') == 1234567.89

    @pytest.mark.parametrize('text,expected', [
        ('12,3 млн €', 12_300_000.0),
        ('450 хил. €', 450_000.0),
        ('1,2 млрд €', 1_200_000_000.0),
        ('29 524,71 €', 29524.71),
    ])
    def test_съкратените_суми_на_sigma(self, text, expected):
        assert parse_sigma_amount(text) == pytest.approx(expected, abs=0.01)

    def test_sigma_без_сума_връща_none(self):
        assert parse_sigma_amount('няма данни') is None

    def test_фиксираният_курс(self):
        assert bgn_to_eur(1.95583) == pytest.approx(1.0)
