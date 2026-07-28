"""Тестове, за които е нужна схема — сливане на лица и разписанието за НАП.

Тук е единственото място, което вдига база: SQLite в паметта, без файл и без
мрежа. Двете теми са заедно, защото и двете зависят не от изчисление, а от
това какво прави базата — и в двата случая грешката е мълчалива.

СЛИВАНЕ НА ЛИЦА. Зависи от реда, в който SQLAlchemy пуска UPDATE, DELETE и
каскадите. Този ред вече е чупил данните по два различни начина:

    · присвояване на уникален идентификатор преди изтриването на изоставения
      запис → нарушено ограничение за уникалност и провалено обхождане
    · изтриване на изоставения запис преди записването на пренесените участия →
      каскадата ги отнася и лицето остава с половината си фирми, без грешка

Второто е по-опасното: лицето не стига до прага MIN_FIRMS и връзките му тихо
изчезват от мрежата.

РАЗПИСАНИЕТО ЗА НАП. Повторният внос на същата публикация трие реда в
nap_lists, а network_runs.nap_list_id е с ON DELETE SET NULL — една повтаряща
се задача би откачила досегашните анализи от списъка, с който са направени.
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from opg.db.base import Base
from opg.db.models import NapList, NetworkRun, Participation, Person
from opg.services import nap as nap_service
from opg.services.persons import PersonResolver
from opg.services.projects import create_project, upsert_firm

ХЕШ = 'e455ccc88fa9982f3843de1d819ce063adbec7924be6e31f27cf6704f5532b96'
ДРУГ_ХЕШ = '0e654e5d3e45210af49c4cecc340e5b7894c4da6f17d4d0e4f4b559c1a9d2cfa'


class ФалшивоAPI:
    """Справочното API, колкото трябва за проверката на разписанието."""

    def __init__(self, nra_through: str, debtors: list[dict] | None = None) -> None:
        self.nra_through = nra_through
        self.debtors_payload = {
            'data_current_as_of': nra_through,
            'debtors': debtors if debtors is not None else [
                {'eik': '131086308', 'name': 'А ЕООД', 'amount_eur_cents': 100000},
            ],
        }
        self.stats_calls = 0
        self.debtors_calls = 0

    def stats(self) -> dict:
        self.stats_calls += 1
        return {'local_db': {'nra_through': self.nra_through}}

    def debtors(self, eiks=None) -> dict:
        self.debtors_calls += 1
        return self.debtors_payload

    def close(self) -> None:
        pass


@pytest.fixture
def db() -> Session:
    """Празна схема в паметта, със същите настройки на сесията като в работа.

    PRAGMA foreign_keys=ON НЕ е излишно. SQLite по подразбиране НЕ налага
    външните ключове, тоест ON DELETE SET NULL мълчи и всяка проверка около
    него минава, каквото и да прави кодът. Postgres го налага — без този ред
    тестът дава фалшива увереност точно за поведението, което пази.
    """
    engine = create_engine('sqlite://')

    @event.listens_for(engine, 'connect')
    def _enforce_foreign_keys(dbapi_connection, _record) -> None:
        dbapi_connection.execute('PRAGMA foreign_keys=ON')

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with factory() as session:
        yield session


@pytest.fixture
def фирми(db):
    """Две дружества, в които да се вписват лицата."""
    a, _ = upsert_firm(db, '131086308', 'А ЕООД')
    b, _ = upsert_firm(db, '203338831', 'Б ЕООД')
    db.flush()
    return a, b


class TestРазпознаване:
    def test_сиела_и_регистърът_дават_едно_лице(self, db, фирми):
        """Мостът е нормализираното име: Сиела пише с версали, регистърът — не."""
        а, б = фирми
        resolver = PersonResolver(db)

        от_сиела = resolver.resolve(name='ИВАН ПЕТРОВ ГЕОРГИЕВ', egn='7001011234')
        resolver.link(а.id, от_сиела, role='Управители', source='ciela')
        от_регистъра = resolver.resolve(name='Иван Петров Георгиев', registry_indent=ХЕШ)
        resolver.link(б.id, от_регистъра, role='Управители', source='registry')
        db.flush()

        assert от_сиела.id == от_регистъра.id
        assert от_сиела.egn == '7001011234'
        assert от_сиела.registry_indent == ХЕШ

    def test_егн_остава_водещо_пред_indent(self, db):
        """indent е хеш на ЕГН — не бива да измества самото ЕГН в ключа."""
        resolver = PersonResolver(db)
        person = resolver.resolve(name='Иван Петров', egn='7001011234', registry_indent=ХЕШ)
        assert person.key == 'egn_7001011234'

    def test_лице_само_от_регистъра_има_ключ_по_indent(self, db):
        """Иначе ключът е името и съименниците се сливат в един възел."""
        resolver = PersonResolver(db)
        person = resolver.resolve(name='Иван Петров', registry_indent=ХЕШ)
        assert person.key == f'ind_{ХЕШ}'

    def test_съименници_с_различно_егн_не_се_сливат(self, db):
        resolver = PersonResolver(db)
        първи = resolver.resolve(name='Петър Петров', egn='8001011234')
        втори = resolver.resolve(name='Петър Петров', egn='8001019999')
        assert първи.id != втори.id

    def test_съименници_с_различен_indent_не_се_сливат(self, db):
        resolver = PersonResolver(db)
        първи = resolver.resolve(name='Петър Петров', registry_indent=ХЕШ)
        втори = resolver.resolve(name='Петър Петров', registry_indent=ДРУГ_ХЕШ)
        assert първи.id != втори.id


class TestСливане:
    def _два_записа(self, db, фирми):
        """Едно лице, попаднало в базата като два записа с различни данни."""
        а, б = фирми
        от_регистъра = Person(registry_indent=ХЕШ, name='Мария Колева', norm_name='МАРИЯ КОЛЕВА')
        от_gestapo = Person(gestapo_id='999', name='Мария Колева', norm_name='МАРИЯ КОЛЕВА')
        db.add_all([от_регистъра, от_gestapo])
        db.flush()

        resolver = PersonResolver(db)
        resolver.link(а.id, от_регистъра, role='Съдружници')
        resolver.link(б.id, от_gestapo, role='Управители')
        db.flush()
        return resolver

    def test_остава_един_запис_с_всички_идентификатори(self, db, фирми):
        resolver = self._два_записа(db, фирми)

        слято = resolver.resolve(name='Мария Колева', gestapo_id='999', registry_indent=ХЕШ)
        db.flush()

        assert слято.gestapo_id == '999'
        assert слято.registry_indent == ХЕШ
        assert db.query(Person).filter(Person.norm_name == 'МАРИЯ КОЛЕВА').count() == 1

    def test_участията_на_изоставения_запис_оцеляват(self, db, фирми):
        """Каскадата по Person.participations не бива да ги отнесе.

        Загубата им е мълчалива: лицето просто спира да стига до MIN_FIRMS.
        """
        resolver = self._два_записа(db, фирми)

        слято = resolver.resolve(name='Мария Колева', gestapo_id='999', registry_indent=ХЕШ)
        db.flush()

        участия = db.query(Participation).filter(Participation.person_id == слято.id).all()
        assert sorted(u.role for u in участия) == ['Съдружници', 'Управители']
        assert db.query(Participation).count() == 2

    def test_дублиращо_участие_не_нарушава_ключа(self, db, фирми):
        """Една и съща фирма с една и съща роля в двата записа."""
        а, _ = фирми
        първи = Person(registry_indent=ХЕШ, name='Мария Колева', norm_name='МАРИЯ КОЛЕВА')
        втори = Person(gestapo_id='999', name='Мария Колева', norm_name='МАРИЯ КОЛЕВА')
        db.add_all([първи, втори])
        db.flush()

        resolver = PersonResolver(db)
        resolver.link(а.id, първи, role='Управители')
        resolver.link(а.id, втори, role='Управители')
        db.flush()

        слято = resolver.resolve(name='Мария Колева', gestapo_id='999', registry_indent=ХЕШ)
        db.flush()

        участия = db.query(Participation).filter(Participation.person_id == слято.id).all()
        assert len(участия) == 1


class TestРазписаниеНаНАП:
    """Повтарящата се проверка за нова публикация на списъка.

    Тя не е „внеси пак". Повторният внос на същата публикация трие и създава
    наново реда в nap_lists, а network_runs.nap_list_id е с ON DELETE SET NULL:
    едно нощно пускане би откачило мълчаливо всички досегашни анализи от
    списъка, с който са направени. Затова тук се проверява точно кога НЕ внася.
    """

    def _внеси(self, db, дата: str):
        api = ФалшивоAPI(дата)
        nap_service.import_debtors_from_api(db, client=api)
        db.flush()
        return api

    def test_непроменена_публикация_не_се_внася_наново(self, db):
        self._внеси(db, '28.07.2026')
        api = ФалшивоAPI('28.07.2026')

        result = nap_service.sync_debtors(db, client=api)

        assert result.imported is False
        assert api.debtors_calls == 0, 'изтегли стоте хиляди реда без нужда'
        assert db.query(NapList).count() == 1

    def test_анализът_запазва_връзката_със_списъка(self, db):
        """Същината: пропуснатият внос пази nap_list_id на досегашните анализи."""
        self._внеси(db, '28.07.2026')
        списък = db.query(NapList).one()
        проучване = create_project(db, name='Проба', slug='proba')
        run = NetworkRun(
            project_id=проучване.id, nap_list_id=списък.id,
            min_firms=3, min_shared=2, bgn_eur_rate=1.95583,
        )
        db.add(run)
        db.flush()

        nap_service.sync_debtors(db, client=ФалшивоAPI('28.07.2026'))
        db.flush()

        # refresh, а не проверка на обекта в паметта: SET NULL се случва в
        # базата, не през ORM, и заредената стойност не се опреснява сама.
        db.refresh(run)
        assert run.nap_list_id == списък.id

    def test_нова_публикация_се_внася(self, db):
        self._внеси(db, '28.07.2026')
        api = ФалшивоAPI('29.07.2026')

        result = nap_service.sync_debtors(db, client=api)

        assert result.imported is True
        assert api.debtors_calls == 1
        assert db.query(NapList).count() == 2

    def test_по_стара_публикация_не_замества_по_новата(self, db):
        """Върната назад дата отсреща не бива да смени картината."""
        self._внеси(db, '28.07.2026')
        result = nap_service.sync_debtors(db, client=ФалшивоAPI('01.01.2026'))
        assert result.imported is False

    def test_празна_база_внася(self, db):
        api = ФалшивоAPI('28.07.2026')
        result = nap_service.sync_debtors(db, client=api)
        assert result.imported is True
        assert api.debtors_calls == 1

    def test_неизвестна_дата_отсреща_внася(self, db):
        """„Не знам" се разрешава в полза на вноса: по-добре излишен, отколкото
        пропусната публикация."""
        self._внеси(db, '28.07.2026')
        result = nap_service.sync_debtors(db, client=ФалшивоAPI(''))
        assert result.imported is True

    def test_изрично_поисканият_внос_минава_през_проверката(self, db):
        self._внеси(db, '28.07.2026')
        api = ФалшивоAPI('28.07.2026')
        result = nap_service.sync_debtors(db, client=api, force=True)
        assert result.imported is True
        assert api.debtors_calls == 1

    def test_отчетът_не_смесва_двете_значения_на_imported(self, db):
        """NapImportStats.imported е брой редове, а тук е „имаше ли внос"."""
        payload = nap_service.sync_debtors(db, client=ФалшивоAPI('28.07.2026')).as_dict()
        assert payload['imported'] is True
        assert payload['rows'] == 1
