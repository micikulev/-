"""Тестове на разчитането на справките.

Най-важният от тях е test_лицата_остават_в_своето_дружество. Старият
import_data.py записваше data.txt на два блока — първо всички фирми, после
всички лица — с което връзката „кое лице в коя фирма" се губеше, а opg.py
после приписваше всички лица на последната фирма по азбучен ред.
"""
from __future__ import annotations

from opg.sources.ciela import (
    build_name_to_egn,
    extract_firm_name,
    extract_person_name,
    parse_data_txt,
    parse_entries,
)

# Справка във вида, в който излиза от правния софтуер.
SPRAVKA = [
    (0, 'БЛ - Ритейл Риъл Естейт, гр. София, общ. Столична, ЕИК: 204789342'),
    (1, 'Стратия Димитров Стратиев, ЕГН: 7403127803, 06.03.2019 Управител'),
    (1, 'Мария Кирилова Тодорова, ЕГН: 0987654321, 06.03.2019 Съдружник'),
    (0, 'СФ-БТ, гр. София, ЕИК: 204464644, Статус: Заличен'),
    (1, 'Стратия Димитров Стратиев, ЕГН: 7403127803, 01.01.2018 Управител'),
]


class TestИзвличанеНаИмена:
    def test_административният_адрес_се_маха(self):
        line = 'КОРИНА БГ, гр. Габрово, общ. Габрово, ЕИК: 131086308'
        assert extract_firm_name(line) == 'КОРИНА БГ'

    def test_името_на_лицето_спира_преди_егн(self):
        line = 'МИРОСЛАВ ИВАНОВ ХИНКОВ, ЕГН: 5911273040, 02.10.2004 Акционер'
        assert extract_person_name(line) == 'МИРОСЛАВ ИВАНОВ ХИНКОВ'


class TestРазчитане:
    def test_намира_дружествата(self):
        result = parse_entries(SPRAVKA)
        assert set(result.firms) == {'204789342', '204464644'}

    def test_лицата_остават_в_своето_дружество(self):
        """Връзката фирма → лице трябва да преживее разчитането.

        Ако се счупи, всички лица се приписват на едно дружество и мрежата
        показва връзки, каквито в регистъра няма.
        """
        result = parse_entries(SPRAVKA)

        first = result.firms['204789342']
        assert set(first.people) == {'7403127803', '0987654321'}

        second = result.firms['204464644']
        assert set(second.people) == {'7403127803'}

    def test_статусът_се_разпознава(self):
        result = parse_entries(SPRAVKA)
        assert result.firms['204464644'].status == 'заличен търговец'
        assert result.firms['204789342'].status == 'развиващ дейност'

    def test_едно_лице_в_две_дружества_е_един_запис(self):
        result = parse_entries(SPRAVKA)
        assert len(result.persons) == 2
        assert result.participation_count == 3

    def test_дружествата_с_000_еик_не_влизат_автоматично(self):
        """Иначе една община свързва всички с всички."""
        lines = [
            (0, 'ОБЩИНА СОФИЯ, гр. София, ЕИК: 000696327'),
            (1, 'ПОДЧИНЕНО ДРУЖЕСТВО ЕООД, гр. София, ЕИК: 131086308'),
            (0, 'НЕЗАВИСИМА ФИРМА ООД, гр. Варна, ЕИК: 103123456'),
        ]
        result = parse_entries(lines)

        assert '000696327' in result.state_trees
        assert '000696327' not in result.firms
        # Дъщерното дружество е дете на 000 блока, не самостоятелна фирма.
        assert set(result.firms) == {'103123456'}

    def test_редовете_без_идентификатор_се_броят_като_пропуснати(self):
        result = parse_entries([(0, 'Някакъв заглавен ред без данни')])
        assert result.skipped_lines == 1
        assert not result.firms


class TestМостКъмЕгн:
    def test_еднозначните_имена_дават_мост(self):
        result = parse_entries(SPRAVKA)
        bridge = build_name_to_egn(result)
        assert bridge['СТРАТИЯ ДИМИТРОВ СТРАТИЕВ'] == '7403127803'

    def test_двусмислените_имена_се_пропускат(self):
        """По-добре без ЕГН, отколкото с грешно."""
        lines = [
            (0, 'ФИРМА А ООД, ЕИК: 131086308'),
            (1, 'ИВАН ИВАНОВ ИВАНОВ, ЕГН: 1111111111'),
            (0, 'ФИРМА Б ООД, ЕИК: 103123456'),
            (1, 'ИВАН ИВАНОВ ИВАНОВ, ЕГН: 2222222222'),
        ]
        bridge = build_name_to_egn(parse_entries(lines))
        assert 'ИВАН ИВАНОВ ИВАНОВ' not in bridge


class TestСтарФормат:
    def test_чете_стар_data_txt(self, tmp_path):
        path = tmp_path / 'data.txt'
        path.write_text(
            '# коментар, който се игнорира\n'
            'ФИРМА ЕООД, ЕИК: 131086308\n'
            'ИВАН ПЕТРОВ ГЕОРГИЕВ, ЕГН: 1234567890\n',
            encoding='utf-8',
        )
        result = parse_data_txt(path)
        assert set(result.firms) == {'131086308'}
        assert set(result.firms['131086308'].people) == {'1234567890'}
