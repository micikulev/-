"""Моделите в Postgres.

Заменят Excel файловете, които старите скриптове си подаваха един на друг.
Три разлики си струва да се знаят предварително:

1.  Участниците вече не са 30 групи колони в един широк ред, а редове в
    таблицата participations. Ограничението MAX_PEOPLE=30, което мълчаливо
    отрязваше дружествата с повече вписани лица, отпада.

2.  Финансиранията са редове в firm_grants, а не по две колони на финансиращ.
    Нов финансиращ вече не изисква промяна по схемата.

3.  Списъкът на НАП се пази с версии (nap_lists). Един анализ сочи към
    конкретна версия, така че резултатът е възпроизводим и след като НАП
    публикува нов списък.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from opg.db.base import Base

# JSONB в Postgres, обикновен JSON навсякъде другаде (например SQLite в тестове).
JSONType = JSON().with_variant(JSONB(), 'postgresql')


class TimestampMixin:
    """Кога е създаден и кога последно променян записът."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )


# ══════════════════════════════════════════════════════════════════════════════
# ПРОУЧВАНЕ
# ══════════════════════════════════════════════════════════════════════════════
class Project(Base, TimestampMixin):
    """Едно проучване — обхватът, от който тръгва анализът.

    Правилото за трите фирми от ръководството живее тук: описанието и
    обосновката се пазят до данните, за да може обхватът да бъде защитен,
    ако бъде оспорен.
    """

    __tablename__ = 'projects'

    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    description: Mapped[str | None] = mapped_column(Text)
    # До кое ниво са извадени справките за взаимосвързаности (2 или 4).
    source_depth: Mapped[int | None] = mapped_column(Integer)
    # Свободни бележки: на какво основание е избрана всяка изходна фирма.
    scope_notes: Mapped[str | None] = mapped_column(Text)

    firms: Mapped[list[ProjectFirm]] = relationship(
        back_populates='project', cascade='all, delete-orphan'
    )
    network_runs: Mapped[list[NetworkRun]] = relationship(
        back_populates='project', cascade='all, delete-orphan'
    )

    def __repr__(self) -> str:
        return f'<Project {self.slug}>'


class ProjectFirm(Base):
    """Коя фирма влиза в кое проучване и как е попаднала там."""

    __tablename__ = 'project_firms'
    __table_args__ = (
        UniqueConstraint('project_id', 'firm_id', name='uq_project_firm'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey('projects.id', ondelete='CASCADE'), index=True
    )
    firm_id: Mapped[int] = mapped_column(
        ForeignKey('firms.id', ondelete='CASCADE'), index=True
    )
    # 0 = дошла от справката; 1 = вложена фирма, открита в Цикъл 1 (шапка).
    depth: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # ЕИК на дружеството, през което е открита вложената фирма.
    parent_eik: Mapped[str | None] = mapped_column(String(13))
    added_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    project: Mapped[Project] = relationship(back_populates='firms')
    firm: Mapped[Firm] = relationship(back_populates='projects')


# ══════════════════════════════════════════════════════════════════════════════
# ФИРМИ И ЛИЦА
# ══════════════════════════════════════════════════════════════════════════════
class Firm(Base, TimestampMixin):
    """Търговско дружество, разпознато по ЕИК.

    Записът е глобален, а не на проучване: ЕИК-ът е един и същ факт за всички
    проучвания, а обхождането на източника е скъпо и не бива да се повтаря.
    """

    __tablename__ = 'firms'

    id: Mapped[int] = mapped_column(primary_key=True)
    eik: Mapped[str] = mapped_column(String(13), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(512), default='')
    status: Mapped[str] = mapped_column(String(64), default='')
    is_institution: Mapped[bool] = mapped_column(Boolean, default=False)

    # ── Обхождане на gestapo.bg ──────────────────────────────────────────────
    # NULL в checked_at означава „предстои" — това замества колоната Processed
    # и temp_processing.jsonl наведнъж.
    gestapo_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    gestapo_result: Mapped[str | None] = mapped_column(String(16))  # hit|miss|error
    gestapo_error: Mapped[str | None] = mapped_column(Text)
    grants_total_eur: Mapped[float | None] = mapped_column(Float)

    # ── Справочно API ────────────────────────────────────────────────────────
    # Отделна колона за възобновяване, а не преизползване на gestapo_checked_at:
    # двата източника се пускат независимо и всеки трябва да помни своето.
    registry_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    registry_result: Mapped[str | None] = mapped_column(String(16))  # hit|miss|blocked|error
    registry_error: Mapped[str | None] = mapped_column(Text)
    registry_source: Mapped[str | None] = mapped_column(String(32))
    legal_form: Mapped[str | None] = mapped_column(String(64))

    # Регистрация по ЗДДС. None значи „не е проверявано"; False — проверено и
    # нерегистрирано. Разликата има значение при преценка на дейността.
    vat_number: Mapped[str | None] = mapped_column(String(24))
    vat_registered: Mapped[bool | None] = mapped_column(Boolean)
    vat_status: Mapped[str | None] = mapped_column(String(64))

    # ── Плащания от държавния бюджет (СЕБРА) ─────────────────────────────────
    # Подаването не носи ЕИК — свързването е по наименование. sebra_match_type
    # казва колко е сигурно и без него сумата не бива да влиза в публикация.
    sebra_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sebra_total_eur: Mapped[float | None] = mapped_column(Float)
    sebra_total_bgn: Mapped[float | None] = mapped_column(Float)
    sebra_payments: Mapped[int | None] = mapped_column(Integer)
    sebra_first_date: Mapped[str | None] = mapped_column(String(10))
    sebra_last_date: Mapped[str | None] = mapped_column(String(10))
    sebra_match_type: Mapped[str | None] = mapped_column(String(16))

    # ── Обществени поръчки (sigma.midt.bg) ───────────────────────────────────
    sigma_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sigma_participates: Mapped[bool | None] = mapped_column(Boolean)
    sigma_total_eur: Mapped[float | None] = mapped_column(Float)
    sigma_contracts: Mapped[int | None] = mapped_column(Integer)
    sigma_institutions: Mapped[int | None] = mapped_column(Integer)
    sigma_sector: Mapped[str | None] = mapped_column(String(255))
    sigma_period: Mapped[str | None] = mapped_column(String(128))
    sigma_url: Mapped[str | None] = mapped_column(String(512))
    sigma_error: Mapped[str | None] = mapped_column(Text)

    participations: Mapped[list[Participation]] = relationship(
        back_populates='firm', cascade='all, delete-orphan'
    )
    grants: Mapped[list[FirmGrant]] = relationship(
        back_populates='firm', cascade='all, delete-orphan'
    )
    projects: Mapped[list[ProjectFirm]] = relationship(
        back_populates='firm', cascade='all, delete-orphan'
    )

    def __repr__(self) -> str:
        return f'<Firm {self.eik} {self.name[:30]}>'


class Person(Base, TimestampMixin):
    """Физическо лице, вписано в едно или повече дружества.

    Двата източника описват едно и също лице различно: Сиела дава ЕГН и
    изписва имената с главни букви, gestapo дава person_id и роля, но пише с
    малки и не дава ЕГН. norm_name е мостът между тях — затова е индексиран и
    задължителен.
    """

    __tablename__ = 'persons'
    __table_args__ = (
        Index('ix_persons_norm_name', 'norm_name'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # ЕГН идва само от Сиела и е водещо — не се презаписва от gestapo.
    egn: Mapped[str | None] = mapped_column(String(10), unique=True, index=True)
    # person_id идва само от gestapo.
    gestapo_id: Mapped[str | None] = mapped_column(String(32), unique=True, index=True)
    # indent идва само от справочното API — устойчивият идентификатор на лицето
    # в Търговския регистър.
    #
    # ЛИЧНИ ДАННИ: това е хеш на ЕГН. Пространството на ЕГН е малко и напълно
    # изчерпаемо, тоест хешът се обръща с проста атака по речник. Пази се и се
    # изнася при същия режим като самото ЕГН — не е псевдонимизация.
    registry_indent: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(255))
    norm_name: Mapped[str] = mapped_column(String(255), nullable=False)

    participations: Mapped[list[Participation]] = relationship(
        back_populates='person', cascade='all, delete-orphan'
    )

    @property
    def key(self) -> str:
        """Каноничен ключ: person_id > ЕГН > indent > нормализирано име.

        indent влиза преди името, а не преди ЕГН: ЕГН-то от Сиела е самият
        идентификатор, докато indent е негов хеш, чието съответствие не можем
        да проверим. Лице, което вече има person_id или ЕГН, запазва ключа си —
        иначе резултатите от предишни анализи биха престанали да се сравняват.
        """
        if self.gestapo_id:
            return f'pid_{self.gestapo_id}'
        if self.egn:
            return f'egn_{self.egn}'
        if self.registry_indent:
            return f'ind_{self.registry_indent}'
        return f'name_{self.norm_name}'

    def __repr__(self) -> str:
        return f'<Person {self.name}>'


class Participation(Base):
    """Едно лице, вписано в едно дружество с една роля.

    Едно лице често заема повече от една роля в едно дружество (например
    Управител и Едноличен собственик). Тук това са отделни редове; сумите се
    броят по уникално дружество, а не по ред.
    """

    __tablename__ = 'participations'
    __table_args__ = (
        UniqueConstraint('firm_id', 'person_id', 'role', name='uq_participation'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    firm_id: Mapped[int] = mapped_column(
        ForeignKey('firms.id', ondelete='CASCADE'), index=True
    )
    person_id: Mapped[int] = mapped_column(
        ForeignKey('persons.id', ondelete='CASCADE'), index=True
    )
    role: Mapped[str] = mapped_column(String(128), default='')
    # Колко организации показва източникът за това лице (собствената му бройка).
    org_count: Mapped[int | None] = mapped_column(Integer)
    # ciela | gestapo | registry — откъде е дошъл записът.
    source: Mapped[str] = mapped_column(String(16), default='ciela')

    firm: Mapped[Firm] = relationship(back_populates='participations')
    person: Mapped[Person] = relationship(back_populates='participations')


class FirmGrant(Base):
    """Получено финансиране от един източник за едно дружество."""

    __tablename__ = 'firm_grants'
    __table_args__ = (
        UniqueConstraint('firm_id', 'source_key', name='uq_firm_grant'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    firm_id: Mapped[int] = mapped_column(
        ForeignKey('firms.id', ondelete='CASCADE'), index=True
    )
    # Съответства на GrantSource.key от opg.constants.
    source_key: Mapped[str] = mapped_column(String(48), index=True)
    amount_eur: Mapped[float] = mapped_column(Float, default=0.0)
    project_count: Mapped[int] = mapped_column(Integer, default=0)
    collected_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    firm: Mapped[Firm] = relationship(back_populates='grants')


# ══════════════════════════════════════════════════════════════════════════════
# НАП — СПИСЪК НА ДЛЪЖНИЦИТЕ
# ══════════════════════════════════════════════════════════════════════════════
class NapList(Base):
    """Една публикация на списъка по чл. 182, ал. 3, т. 2 от ДОПК.

    Пази се с версии, защото актуалността на списъка определя актуалността на
    целия анализ. Стар списък означава дълг, който може отдавна да е погасен.
    """

    __tablename__ = 'nap_lists'

    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(255))
    # Датата „към ..." от заглавието на файла.
    list_date: Mapped[date | None] = mapped_column(Date, index=True)
    source_file: Mapped[str | None] = mapped_column(String(512))
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    skipped_count: Mapped[int] = mapped_column(Integer, default=0)
    # Списъкът от 2026 г. насетне е само в евро — тук се вижда какво е имало.
    has_bgn_amounts: Mapped[bool] = mapped_column(Boolean, default=False)
    imported_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    debts: Mapped[list[NapDebt]] = relationship(
        back_populates='nap_list', cascade='all, delete-orphan'
    )


class NapDebt(Base):
    """Един длъжник в една публикация на списъка."""

    __tablename__ = 'nap_debts'
    __table_args__ = (
        UniqueConstraint('nap_list_id', 'eik', name='uq_nap_debt'),
        Index('ix_nap_debts_eik', 'eik'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    nap_list_id: Mapped[int] = mapped_column(
        ForeignKey('nap_lists.id', ondelete='CASCADE'), index=True
    )
    eik: Mapped[str] = mapped_column(String(13))
    firm_name: Mapped[str] = mapped_column(String(512), default='')
    territorial_directorate: Mapped[str] = mapped_column(String(128), default='')
    amount_bgn: Mapped[float] = mapped_column(Float, default=0.0)
    amount_eur: Mapped[float] = mapped_column(Float, default=0.0)
    # Датата, на която длъжникът е добавен в списъка.
    listed_on: Mapped[str] = mapped_column(String(32), default='')

    nap_list: Mapped[NapList] = relationship(back_populates='debts')


# ══════════════════════════════════════════════════════════════════════════════
# АНАЛИЗ
# ══════════════════════════════════════════════════════════════════════════════
class NetworkRun(Base):
    """Един анализ с конкретни прагове.

    Праговете се пазят до резултата, защото всяка тяхна промяна променя
    картината и трябва да се посочва във всеки публикуван материал.
    """

    __tablename__ = 'network_runs'

    id: Mapped[int] = mapped_column(primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey('projects.id', ondelete='CASCADE'), index=True
    )
    nap_list_id: Mapped[int | None] = mapped_column(
        ForeignKey('nap_lists.id', ondelete='SET NULL')
    )
    min_firms: Mapped[int] = mapped_column(Integer)
    min_shared: Mapped[int] = mapped_column(Integer)
    bgn_eur_rate: Mapped[float] = mapped_column(Float)
    node_count: Mapped[int] = mapped_column(Integer, default=0)
    edge_count: Mapped[int] = mapped_column(Integer, default=0)
    # Обобщенията по УНИКАЛНА фирма — това са числата за публикация.
    totals: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    project: Mapped[Project] = relationship(back_populates='network_runs')
    nodes: Mapped[list[NetworkNode]] = relationship(
        back_populates='run', cascade='all, delete-orphan'
    )
    edges: Mapped[list[NetworkEdge]] = relationship(
        back_populates='run', cascade='all, delete-orphan'
    )


class NetworkNode(Base):
    """Едно лице от ядрото в конкретен анализ."""

    __tablename__ = 'network_nodes'
    __table_args__ = (
        UniqueConstraint('run_id', 'person_key', name='uq_network_node'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey('network_runs.id', ondelete='CASCADE'), index=True
    )
    person_key: Mapped[str] = mapped_column(String(255))
    label: Mapped[str] = mapped_column(String(255))
    egn: Mapped[str | None] = mapped_column(String(10))
    gestapo_id: Mapped[str | None] = mapped_column(String(32))
    group: Mapped[str] = mapped_column(String(32))

    firms_total: Mapped[int] = mapped_column(Integer, default=0)
    firms_active: Mapped[int] = mapped_column(Integer, default=0)
    firms_inactive: Mapped[int] = mapped_column(Integer, default=0)

    nap_bgn: Mapped[float] = mapped_column(Float, default=0.0)
    nap_eur: Mapped[float] = mapped_column(Float, default=0.0)
    nap_firms: Mapped[int] = mapped_column(Integer, default=0)
    sigma_eur: Mapped[float] = mapped_column(Float, default=0.0)
    sigma_firms: Mapped[int] = mapped_column(Integer, default=0)
    eu_eur: Mapped[float] = mapped_column(Float, default=0.0)
    dfz_eur: Mapped[float] = mapped_column(Float, default=0.0)
    grant_eur: Mapped[float] = mapped_column(Float, default=0.0)

    roles: Mapped[str] = mapped_column(Text, default='')
    firm_eiks: Mapped[list[str]] = mapped_column(JSONType, default=list)

    run: Mapped[NetworkRun] = relationship(back_populates='nodes')


class NetworkEdge(Base):
    """Връзка между двама души от ядрото в конкретен анализ."""

    __tablename__ = 'network_edges'
    __table_args__ = (
        UniqueConstraint('run_id', 'source_key', 'target_key', name='uq_network_edge'),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey('network_runs.id', ondelete='CASCADE'), index=True
    )
    source_key: Mapped[str] = mapped_column(String(255))
    target_key: Mapped[str] = mapped_column(String(255))
    source_label: Mapped[str] = mapped_column(String(255))
    target_label: Mapped[str] = mapped_column(String(255))

    weight: Mapped[int] = mapped_column(Integer, default=0)
    shared_firms: Mapped[int] = mapped_column(Integer, default=0)
    financial_firms: Mapped[int] = mapped_column(Integer, default=0)
    structural_firms: Mapped[int] = mapped_column(Integer, default=0)
    edge_type: Mapped[str] = mapped_column(String(16))

    nap_bgn: Mapped[float] = mapped_column(Float, default=0.0)
    nap_eur: Mapped[float] = mapped_column(Float, default=0.0)
    sigma_eur: Mapped[float] = mapped_column(Float, default=0.0)
    eu_eur: Mapped[float] = mapped_column(Float, default=0.0)
    grant_eur: Mapped[float] = mapped_column(Float, default=0.0)
    firm_eiks: Mapped[list[str]] = mapped_column(JSONType, default=list)

    run: Mapped[NetworkRun] = relationship(back_populates='edges')


# ══════════════════════════════════════════════════════════════════════════════
# ЗАДАЧИ
# ══════════════════════════════════════════════════════════════════════════════
class Job(Base):
    """Проследяване на дълга задача (обхождане, анализ, износ).

    Напредъкът се пази в базата, а не само в Celery, защото обхожданията траят
    часове и трябва да преживяват рестарт на worker-а и на брокера.
    """

    __tablename__ = 'jobs'

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    celery_id: Mapped[str | None] = mapped_column(String(64), unique=True, index=True)
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey('projects.id', ondelete='CASCADE'), index=True
    )
    # collect_gestapo | collect_sigma | import_nap | build_network | export
    kind: Mapped[str] = mapped_column(String(32), index=True)
    # pending | running | rate_limited | done | failed | cancelled
    state: Mapped[str] = mapped_column(String(16), default='pending', index=True)

    total: Mapped[int] = mapped_column(Integer, default=0)
    processed: Mapped[int] = mapped_column(Integer, default=0)
    succeeded: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)

    params: Mapped[dict[str, Any]] = mapped_column(JSONType, default=dict)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONType)
    message: Mapped[str | None] = mapped_column(Text)

    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    @property
    def progress(self) -> float:
        """Дял завършена работа между 0 и 1."""
        return round(self.processed / self.total, 4) if self.total else 0.0
