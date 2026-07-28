"""Схеми за вход и изход на API-то.

Задължително: изходът, който съдържа ЕГН, е отделен от този, който не съдържа.
PersonNode носи ЕГН и се ползва само от вътрешните изгледи; PublicNode е за
всичко, което може да излезе навън.
"""
from __future__ import annotations

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ══════════════════════════════════════════════════════════════════════════════
# ПРОУЧВАНИЯ
# ══════════════════════════════════════════════════════════════════════════════
class ProjectCreate(BaseModel):
    name: str = Field(..., min_length=2, max_length=255)
    slug: str | None = Field(None, max_length=80)
    description: str | None = None
    source_depth: int | None = Field(
        None, ge=1, le=7,
        description='До кое ниво са извадени справките за взаимосвързаности (2 или 4).',
    )
    scope_notes: str | None = Field(
        None,
        description='На какво основание е избрана всяка изходна фирма. '
                    'Записва се, за да може обхватът да бъде защитен.',
    )


class ProjectOut(ORMModel):
    id: int
    slug: str
    name: str
    description: str | None
    source_depth: int | None
    scope_notes: str | None
    created_at: datetime


class CapabilitiesOut(BaseModel):
    """Какво може тази инсталация.

    Интерфейсите питат това при отваряне, за да показват само действащите
    бутони — иначе предлагат действие, което отсрещната страна ще откаже.
    """

    companyinfo_enabled: bool
    # Списъкът на длъжниците: двата източника се изключват взаимно.
    nap_file_upload_enabled: bool
    nap_sync_enabled: bool
    # Часовете, в които разписанието проверява за нова публикация. Празен
    # списък значи „никога" — тогава проверката е само ръчна.
    nap_sync_hours: list[int] = Field(default_factory=list)
    nap_upload_disabled_reason: str = ''


class PipelineStatusOut(BaseModel):
    project_slug: str
    project_name: str
    firms_total: int
    firms_depth0: int
    firms_depth1: int
    firms_gestapo_pending: int
    firms_sigma_pending: int
    # Непроверени през справочното API. По подразбиране 0, за да не се чупи
    # отговорът на инсталация, в която адаптерите не се ползват.
    firms_registry_pending: int = 0
    firms_sebra_pending: int = 0
    persons: int
    participations: int
    nap_list: str | None
    network_runs: int


# ══════════════════════════════════════════════════════════════════════════════
# ВНАСЯНЕ
# ══════════════════════════════════════════════════════════════════════════════
class StateTreeOut(BaseModel):
    """Дружество с ЕИК 000... — потребителят решава дали да влезе в анализа."""

    eik: str
    name: str
    children: int


class IngestPreviewOut(BaseModel):
    """Какво съдържа файлът, преди да бъде внесен."""

    upload_id: str = Field(..., description='Подава се на /ingest, за да се внесе файлът.')
    filename: str
    firms: int
    persons: int
    participations: int
    skipped_lines: int
    state_trees: list[StateTreeOut]


class IngestRequest(BaseModel):
    upload_id: str
    include_state_eiks: list[str] = Field(
        default_factory=list,
        description='Кои 000-дружества да влязат. По подразбиране — нито едно.',
    )


# ══════════════════════════════════════════════════════════════════════════════
# НАП
# ══════════════════════════════════════════════════════════════════════════════
class NapListOut(ORMModel):
    id: int
    label: str
    list_date: date | None
    row_count: int
    has_bgn_amounts: bool
    imported_at: datetime


class NapSummaryOut(BaseModel):
    firms: int
    debtors: int
    total_bgn: float
    total_eur: float
    coverage_pct: float


# ══════════════════════════════════════════════════════════════════════════════
# ЗАДАЧИ
# ══════════════════════════════════════════════════════════════════════════════
class JobOut(ORMModel):
    id: int
    celery_id: str | None
    project_id: int | None
    kind: str
    state: str
    total: int
    processed: int
    succeeded: int
    failed: int
    message: str | None
    result: dict[str, Any] | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime


class TaskAccepted(BaseModel):
    """Отговор при пускане на дълга задача."""

    task_id: str
    kind: str
    message: str


class PurgeResult(BaseModel):
    """Колко записа на приключили задачи са изтрити."""

    deleted: int


class CollectRequest(BaseModel):
    depth: int = Field(0, ge=0, le=1, description='0 = справката, 1 = вложените дружества')
    force: bool = Field(False, description='Проверява наново и вече проверените.')
    limit: int | None = Field(None, ge=1, description='Ограничава броя дружества (за проба).')


class ProcurementRequest(BaseModel):
    force: bool = False
    limit: int | None = Field(None, ge=1)


class RegistryRequest(BaseModel):
    """Заявка към справочното API — регистър или СЕБРА."""

    force: bool = False
    limit: int | None = Field(None, ge=1)
    collect_nested: bool = Field(
        True, description='Да събира ли вложените юридически лица за Цикъл 2.'
    )


# ══════════════════════════════════════════════════════════════════════════════
# МРЕЖА
# ══════════════════════════════════════════════════════════════════════════════
class NetworkBuildRequest(BaseModel):
    """Праговете определят кой попада в анализа и кои съвпадения се броят.

    Всяка промяна променя картината и трябва да се посочва в публикувания
    материал — затова се пазят до резултата.
    """

    min_firms: int | None = Field(None, ge=1, description='Минимален брой участия за ядрото.')
    min_shared: int | None = Field(None, ge=1, description='Минимален брой общи дружества за връзка.')
    nap_list_id: int | None = Field(None, description='Коя публикация на НАП да се ползва.')
    export: bool = Field(True, description='Да изнесе ли файловете веднага.')


class NetworkRunOut(ORMModel):
    id: int
    project_id: int
    nap_list_id: int | None
    min_firms: int
    min_shared: int
    bgn_eur_rate: float
    node_count: int
    edge_count: int
    totals: dict[str, Any]
    created_at: datetime


class NodeOut(ORMModel):
    """Възел БЕЗ ЕГН — за изгледи, които може да излязат навън."""

    person_key: str
    label: str
    group: str
    firms_total: int
    firms_active: int
    firms_inactive: int
    nap_eur: float
    nap_firms: int
    sigma_eur: float
    sigma_firms: int
    eu_eur: float
    dfz_eur: float
    grant_eur: float
    roles: str


class NodeWithEgnOut(NodeOut):
    """Възел С ЕГН — само за вътрешна работа.

    ЕГН е лично данно със засилена защита. Не влиза в публикуван материал.
    """

    egn: str | None
    gestapo_id: str | None
    firm_eiks: list[str]


class EdgeOut(ORMModel):
    source_key: str
    target_key: str
    source_label: str
    target_label: str
    weight: int
    shared_firms: int
    financial_firms: int
    structural_firms: int
    edge_type: str
    nap_eur: float
    sigma_eur: float
    eu_eur: float
    grant_eur: float
    firm_eiks: list[str]


class Page(BaseModel):
    """Обвивка за страницирани отговори."""

    total: int
    limit: int
    offset: int


class NodePage(Page):
    items: list[NodeWithEgnOut]


class EdgePage(Page):
    items: list[EdgeOut]


# ══════════════════════════════════════════════════════════════════════════════
# ДРУЖЕСТВА
# ══════════════════════════════════════════════════════════════════════════════
class FirmOut(ORMModel):
    id: int
    eik: str
    name: str
    status: str
    is_institution: bool
    gestapo_checked_at: datetime | None
    gestapo_result: str | None
    grants_total_eur: float | None
    sigma_checked_at: datetime | None
    sigma_participates: bool | None
    sigma_total_eur: float | None
    sigma_contracts: int | None


class FirmPage(Page):
    items: list[FirmOut]


class ExportFileOut(BaseModel):
    kind: str
    filename: str
    size_bytes: int
    url: str


class HealthOut(BaseModel):
    status: str
    version: str
    database: str
    broker: str
