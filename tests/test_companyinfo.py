"""Тестове на адаптерите към справочното API.

Всичко тук работи с подадени наготово отговори — без мрежа и без база. Целта е
да се хванат точно разминаванията, които иначе минават мълчаливо: сбъркан тип
на лицето, изгубена сума, непозната дата.
"""
from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from opg.config import settings
from opg.services import nap as nap_service
from opg.sources.companyinfo import parse_company, parse_debtors, parse_sebra
from opg.sources.companyinfo.client import CompanyInfoClient
from opg.sources.companyinfo.public_money import parse_sebra_observation
from opg.sources.companyinfo.registry import normalize_role, parse_funding, parse_person_record
from opg.sources.errors import RateLimitedError, SourceError

# Хеш на ЕГН, както го дава регистърът: 64 шестнадесетични знака.
ХЕШ_НА_ЛИЦЕ = 'e455ccc88fa9982f3843de1d819ce063adbec7924be6e31f27cf6704f5532b96'
ДРУГ_ХЕШ = '0e654e5d3e45210af49c4cecc340e5b7894c4da6f17d4d0e4f4b559c1a9d2cfa'


def _отговор(**промени) -> dict:
    """Един резултат от груповата заявка, с разумни стойности по подразбиране."""
    base = {
        'status': 'ok',
        'eik': '131086308',
        'source': 'local',
        'company': {
            'name': 'ГАРАНТ РЕСУРС',
            'eik': '131086308',
            'legal_form': 'ЕООД',
            'status': 'активно',
            'status_normalized': 'active',
            'vat_number': 'BG131086308',
            'vat_registered': True,
            'vat_status': 'регистрирано',
            'people': [
                {'name': 'Иван Петров Георгиев', 'role': 'управител', 'indent': ХЕШ_НА_ЛИЦЕ},
            ],
            'owners': [
                {'name': 'ХОЛДИНГ АД', 'role': 'съдружник (дял 2500)', 'indent': '175253253'},
            ],
        },
    }
    base.update(промени)
    return base


class TestРазчитанеНаДружество:
    def test_лицето_и_фирмата_се_различават_по_indent(self):
        """Хеш → физическо лице; ЕИК → юридическо и кандидат за шапката."""
        snapshot = parse_company(_отговор())

        assert snapshot.result == 'hit'
        assert [p.name for p in snapshot.persons] == ['Иван Петров Георгиев']
        assert [p.firm_eik for p in snapshot.nested_firms] == ['175253253']

    def test_ролята_се_привежда_към_речника_на_gestapo(self):
        snapshot = parse_company(_отговор())
        assert snapshot.persons[0].role == 'Управители'
        assert snapshot.nested_firms[0].role == 'Съдружници'

    def test_зддс_се_пренася(self):
        snapshot = parse_company(_отговор())
        assert snapshot.vat_registered is True
        assert snapshot.vat_number == 'BG131086308'

    def test_нерегистрирано_по_зддс_не_е_същото_като_непроверено(self):
        отговор = _отговор()
        отговор['company']['vat_registered'] = False
        assert parse_company(отговор).vat_registered is False

        отговор['company'].pop('vat_registered')
        assert parse_company(отговор).vat_registered is None

    def test_заличеното_дружество_се_разпознава(self):
        отговор = _отговор()
        отговор['company']['status_normalized'] = 'struck_off'
        assert parse_company(отговор).status == 'заличен търговец'

    def test_мълчанието_за_статуса_не_обявява_дружеството_за_действащо(self):
        """Липсващ статус е празно, не „развиващ дейност".

        Иначе едно мълчание на източника би съживило заличено дружество.
        """
        отговор = _отговор()
        отговор['company'].pop('status')
        отговор['company']['status_normalized'] = 'unknown'
        assert parse_company(отговор).status == ''

    def test_едно_лице_с_две_роли_дава_два_записа(self):
        отговор = _отговор()
        отговор['company']['owners'] = [
            {
                'name': 'Иван Петров Георгиев',
                'role': 'едноличен собственик на капитала',
                'indent': ХЕШ_НА_ЛИЦЕ,
            },
        ]
        roles = sorted(p.role for p in parse_company(отговор).persons)
        assert roles == ['Едноличен собственик на капитала', 'Управители']

    def test_повторено_участие_не_се_дублира(self):
        отговор = _отговор()
        отговор['company']['owners'] = list(отговор['company']['people'])
        assert len(parse_company(отговор).persons) == 1


class TestСъстояниеНаРезултата:
    def test_ненамерено(self):
        assert parse_company({'status': 'not_found', 'eik': '131086308'}).result == 'miss'

    def test_блокирано_не_е_грешка(self):
        """Блокираното дружество трябва да бъде проверено наново."""
        for status in ('blocked', 'rate_limited', 'provider_down'):
            assert parse_company({'status': status}).result == 'blocked'

    def test_грешка(self):
        snapshot = parse_company({'status': 'error', 'error': 'нещо се счупи'})
        assert snapshot.result == 'error'
        assert snapshot.error == 'нещо се счупи'

    def test_ок_без_данни_за_дружеството_не_е_намиране(self):
        assert parse_company({'status': 'ok', 'eik': '131086308'}).result == 'miss'


class TestРоли:
    def test_делът_отпада_от_ролята(self):
        """Иначе всяка различна стойност на дела става отделна роля."""
        assert normalize_role('съдружник (дял 2500)') == 'Съдружници'
        assert normalize_role('съдружник (дял 100 EUR)') == 'Съдружници'

    def test_непозната_роля_се_запазва(self):
        assert normalize_role('заложен кредитор') == 'Заложен кредитор'

    def test_празна_роля(self):
        assert normalize_role('') == 'неизвестна'


ЕВРОФОНДОВЕ = {
    'funders': [
        {
            'name': 'Еврофондове',
            'count': 2,
            'grants': [
                {'total_budget': '17 279,00 лв', 'grant_amount': '10 000,00 лв'},
                {'grant_amount': '145 015,00 EUR'},
            ],
        }
    ]
}


class TestФинансирания:
    def test_приоритетът_на_ключовете_се_спазва(self):
        """„Общ бюджет" бие „БФП" — реално усвоеното е по-важно от одобреното."""
        grants = parse_funding(ЕВРОФОНДОВЕ)
        assert len(grants) == 1
        assert grants[0].source_key == 'eu_funds'
        assert grants[0].project_count == 2
        # 17 279,00 лв → 8834,61 € плюс 145 015,00 €
        assert grants[0].amount_eur == 153849.61

    def test_финансиращ_без_изнесена_сума_се_пропуска(self):
        """ДФЗ ползва ключ, който API-то не изнася — по-добре липсващ ред,
        отколкото мълчалива нула, която значи „няма публични пари"."""
        payload = {
            'funders': [
                {'name': 'Държавен фонд "Земеделие"', 'count': 3, 'grants': [{'title': 'проект'}]}
            ]
        }
        assert parse_funding(payload) == []

    def test_непознат_финансиращ_се_пропуска(self):
        payload = {'funders': [{'name': 'Нещо ново', 'grants': [{'total_budget': '10 лв'}]}]}
        assert parse_funding(payload) == []

    def test_липсващо_финансиране(self):
        assert parse_funding(None) == []


ДЛЪЖНИЦИ = {
    'data_current_as_of': '31.05.2026',
    'count': 2,
    'debtors': [
        {
            'eik': '203338831',
            'name': 'ГАРАНТ РЕСУРС ЕООД',
            'td': 'БУРГАС',
            'amount': '29,524.71',
            'amount_eur_cents': 2952471,
            'amount_bgn': '',
            'amount_bgn_cents': 0,
            'date_included': '21.3.2023',
        },
        {
            'eik': 'няма',
            'name': 'ГРЕШЕН РЕД',
        },
    ],
}


class TestДлъжници:
    def test_датата_на_публикацията(self):
        assert parse_debtors(ДЛЪЖНИЦИ).list_date == date(2026, 5, 31)

    def test_датата_приема_и_iso_запис(self):
        payload = dict(ДЛЪЖНИЦИ, data_current_as_of='2026-05-31')
        assert parse_debtors(payload).list_date == date(2026, 5, 31)

    def test_невалиден_еик_се_пропуска(self):
        result = parse_debtors(ДЛЪЖНИЦИ)
        assert len(result.records) == 1
        assert result.skipped == 1

    def test_центовете_са_водещи(self):
        assert parse_debtors(ДЛЪЖНИЦИ).records[0].amount_eur == 29524.71

    def test_списък_само_в_евро_се_отбелязва(self):
        """От 2026 г. насетне колоната в лева я няма.

        Ако това не се забележи, дружество с милионен дълг минава за
        финансово незначително.
        """
        result = parse_debtors(ДЛЪЖНИЦИ)
        assert result.has_bgn_amounts is False
        # Сумата в лева е изведена по фиксирания курс, а не е нула.
        assert result.records[0].amount_bgn > 0

    def test_суми_в_лева_се_разпознават(self):
        payload = {
            'data_current_as_of': '31.12.2024',
            'debtors': [{
                'eik': '131086308',
                'amount_eur_cents': 63122015,
                'amount_bgn_cents': 123456789,
            }],
        }
        result = parse_debtors(payload)
        assert result.has_bgn_amounts is True
        assert result.records[0].amount_bgn == 1234567.89

    def test_празен_отговор(self):
        result = parse_debtors({})
        assert result.records == []
        assert result.list_date is None


ПЛАЩАНИЯ = {
    'data_through': '2026-06-30',
    'count': 2,
    'recipients': [
        {
            'eik': '131086308',
            'name': 'ГАРАНТ РЕСУРС ЕООД',
            'payments': 12,
            'total_eur_cents': 100000,
            'total_bgn_cents': 195583,
            'first_date': '2021-01-05',
            'last_date': '2026-06-01',
            'match_type': 'exact',
        },
        {
            'eik': '203338831',
            'name': 'ДРУГА ЕООД',
            'payments': 1,
            'total_eur_cents': 5000,
            'match_type': 'ambiguous',
        },
    ],
}


class TestСебра:
    def test_сумите_идват_от_центовете(self):
        records, through = parse_sebra(ПЛАЩАНИЯ)
        assert through == '2026-06-30'
        assert records[0].total_eur == 1000.0
        assert records[0].total_bgn == 1955.83

    def test_общата_сума_превалутира_лявата_част(self):
        records, _ = parse_sebra(ПЛАЩАНИЯ)
        # 1000 € + 1955,83 лв / 1,95583 = 2000 €
        assert records[0].total_combined_eur == 2000.0

    def test_несигурното_съвпадение_се_вижда(self):
        """Подаването не носи ЕИК — свързването е по наименование."""
        records, _ = parse_sebra(ПЛАЩАНИЯ)
        assert records[0].is_ambiguous is False
        assert records[1].is_ambiguous is True

    def test_наблюдението_към_груповата_заявка(self):
        observation = {
            'status': 'found',
            'identifier': '131086308',
            'total_eur': '1000.00',
            'total_bgn': '',
            'payments': 3,
            'match_type': 'despaced',
        }
        record = parse_sebra_observation(observation)
        assert record is not None
        assert record.total_eur == 1000.0
        assert record.total_bgn == 0.0

    def test_ненамереното_наблюдение_е_нищо(self):
        assert parse_sebra_observation({'status': 'not_found'}) is None
        assert parse_sebra_observation(None) is None


class TestСправкаПоЛице:
    def test_дружествата_на_лицето(self):
        record = parse_person_record({
            'indent': ХЕШ_НА_ЛИЦЕ,
            'name': 'Иван Петров Георгиев',
            'companies': [
                {
                    'uic': '131086308',
                    'name': 'ГАРАНТ РЕСУРС',
                    'legal_form': 'ЕООД',
                    'roles': [{'position': 'управител'}, {'position': 'съдружник (дял 50)'}],
                },
                {'uic': 'грешен', 'name': 'НЕ СЕ БРОИ'},
            ],
        })
        assert record is not None
        assert record.company_count == 1
        assert record.companies[0].roles == ['Съдружници', 'Управители']

    def test_без_indent_няма_справка(self):
        assert parse_person_record({'name': 'Някой'}) is None
        assert parse_person_record(None) is None


class TestИзточникНаСписъкаНаНАП:
    """Кой източник обслужва списъка на длъжниците.

    Двата не бива да се ползват едновременно: датата на списъка определя
    актуалността на целия анализ, а по-старият файл би показал погасен дълг
    като текущ.
    """

    def test_без_справочно_апи_файлът_е_разрешен(self, monkeypatch):
        monkeypatch.setattr(settings, 'companyinfo_url', '')
        assert nap_service.file_import_enabled() is True

    def test_със_справочно_апи_файлът_е_изключен(self, monkeypatch):
        monkeypatch.setattr(settings, 'companyinfo_url', 'https://example.invalid')
        assert nap_service.file_import_enabled() is False

    def test_отказът_обяснява_как_се_заобикаля(self, monkeypatch):
        monkeypatch.setattr(settings, 'companyinfo_url', 'https://example.invalid')
        with pytest.raises(nap_service.NapFileImportDisabled) as грешка:
            nap_service.import_debtor_list(None, Path('dlazhnici.txt'))
        assert '--force' in str(грешка.value)


class _ФалшивОтговор:
    """Отговор на requests, колкото ни трябва за проверките."""

    def __init__(self, status_code=200, payload=None, headers=None, text=''):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self.text = text

    def json(self):
        if self._payload is None:
            raise ValueError('няма JSON')
        return self._payload


class _ФалшивСеанс:
    """Замества requests.Session — записва заявките и връща подготвен отговор."""

    def __init__(self, response):
        self.response = response
        self.requests: list[dict] = []
        self.headers: dict[str, str] = {}

    def request(self, method, url, json=None, timeout=None):
        self.requests.append({'method': method, 'url': url, 'json': json})
        return self.response

    def close(self):
        pass


def _клиент(response) -> CompanyInfoClient:
    client = CompanyInfoClient(base_url='https://example.invalid', token='таен-ключ')
    сеанс = _ФалшивСеанс(response)
    # Заглавките се задават в конструктора върху истинския сеанс — пренасяме ги,
    # за да проверяваме с какво реално тръгва заявката.
    сеанс.headers = dict(client.session.headers)
    client.session = сеанс
    return client


class TestКлиент:
    def test_груповата_заявка_носи_настройките(self):
        client = _клиент(_ФалшивОтговор(payload={'results': [{'status': 'ok'}]}))
        client.resolve_bulk(
            [{'eik': '131086308'}],
            include_funding=False,
            include_sebra=True,
            sources=['local'],
        )
        заявка = client.session.requests[0]
        assert заявка['url'].endswith('/resolve/bulk')
        assert заявка['json']['sources'] == ['local']
        assert заявка['json']['include_sebra'] is True
        assert заявка['json']['include_funding'] is False

    def test_разминаване_в_броя_резултати_е_грешка(self):
        """Редът и броят пазят връзката резултат→дружество.

        Ако това се промени мълчаливо, данните на едно дружество се записват
        върху друго — грешка, която никъде не изглежда като грешка.
        """
        client = _клиент(_ФалшивОтговор(payload={'results': []}))
        with pytest.raises(SourceError):
            client.resolve_bulk([{'eik': '131086308'}])

    def test_прекалено_голяма_група_не_се_изпраща(self):
        client = _клиент(_ФалшивОтговор(payload={'results': []}))
        with pytest.raises(SourceError):
            client.resolve_bulk([{'eik': '131086308'}] * 201)
        assert client.session.requests == []

    def test_празната_група_не_ходи_до_мрежата(self):
        client = _клиент(_ФалшивОтговор(payload={'results': []}))
        assert client.resolve_bulk([]) == []
        assert client.session.requests == []

    def test_ограничението_се_различава_от_грешка(self):
        """Пренасрочваме след указаното време, вместо да се проваляме."""
        client = _клиент(_ФалшивОтговор(status_code=429, headers={'Retry-After': '90'}))
        with pytest.raises(RateLimitedError) as грешка:
            client.debtors()
        assert грешка.value.retry_after == 90

    def test_отхвърлен_ключ_сочи_настройката(self):
        client = _клиент(_ФалшивОтговор(
            status_code=401,
            payload={'error': 'unauthorized'},
            headers={'Content-Type': 'application/json'},
        ))
        with pytest.raises(SourceError) as грешка:
            client.debtors()
        assert 'OPG_COMPANYINFO_TOKEN' in str(грешка.value)

    def test_отказ_от_посредник_не_обвинява_ключа(self):
        """403 с HTML идва от CDN/WAF пред API-то, не от самото API.

        Съобщението „провери ключа" тук праща човека да търси проблема на
        грешното място — беше точно така при първото пускане.
        """
        client = _клиент(_ФалшивОтговор(
            status_code=403,
            headers={'Content-Type': 'text/html'},
            text='<html><body><h1>403 Forbidden</h1>',
        ))
        with pytest.raises(SourceError) as грешка:
            client.debtors()
        съобщение = str(грешка.value)
        assert 'OPG_COMPANYINFO_TOKEN' not in съобщение
        assert 'посредник' in съобщение

    def test_заявките_носят_браузърен_агент(self):
        """Без него посредникът пред API-то отказва с 403."""
        client = _клиент(_ФалшивОтговор(payload={'debtors': []}))
        assert 'Mozilla' in client.session.headers['User-Agent']


class TestТайни:
    """Адресът и ключът не бива да излизат в текст, който вижда човек."""

    def test_адресът_и_ключът_се_заместват(self):
        client = CompanyInfoClient(
            base_url='https://tayno.example.net:8443',
            token='klyuch-koyto-ne-bива-da-se-vizhda',
        )
        try:
            съобщение = (
                "HTTPSConnectionPool(host='tayno.example.net', port=8443): "
                'заявка към https://tayno.example.net:8443/resolve/bulk с '
                'klyuch-koyto-ne-bива-da-se-vizhda'
            )
            почистено = client._redact(съобщение)
            assert 'tayno.example.net' not in почистено
            assert 'klyuch-koyto-ne-bива-da-se-vizhda' not in почистено
        finally:
            client.close()
