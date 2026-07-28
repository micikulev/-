"""Изграждане на мрежата — тук се случва същинският анализ.

Заменя OPG_visualizer.py. Резултатът се записва като NetworkRun заедно с
праговете, с които е получен: всяка тяхна промяна променя картината и трябва
да се посочва във всеки публикуван материал.

ДВЕ ПОПРАВКИ СПРЯМО СТАРИЯ СКРИПТ
─────────────────────────────────
1.  „Финансово значение" се определяше по сумата в ЛЕВА. Публикациите на НАП
    от 2026 г. са само в евро, колоната в лева стоеше нула и дружество с
    милионен данъчен дълг се класифицираше като „структурно". Тук проверката е
    по сумата в евро.

2.  ДФЗ не участваше в проверката за финансово значение — единствената
    категория публично финансиране, която не участваше. Сега участва.

И двете променят разпределението на Тип_връзка спрямо стария изход.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from itertools import combinations

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from opg.config import settings
from opg.constants import (
    CATEGORY_DFZ,
    CATEGORY_EU,
    CATEGORY_GRANT,
    EDGE_FINANCIAL,
    EDGE_MIXED,
    EDGE_STRUCTURAL,
    GRANT_BY_KEY,
)
from opg.db.models import (
    Firm,
    NetworkEdge,
    NetworkNode,
    NetworkRun,
    Participation,
    Project,
    ProjectFirm,
)
from opg.logging_utils import get_logger
from opg.normalize import edge_type, is_inactive, person_group
from opg.services.nap import debts_for_project, latest_nap_list

log = get_logger(__name__)


# ══════════════════════════════════════════════════════════════════════════════
# ПРОФИЛИ
# ══════════════════════════════════════════════════════════════════════════════
@dataclass(slots=True)
class FirmProfile:
    """Финансовият профил на едно дружество."""

    eik: str
    name: str
    inactive: bool = False
    nap_bgn: float = 0.0
    nap_eur: float = 0.0
    sigma_eur: float = 0.0
    eu_eur: float = 0.0
    dfz_eur: float = 0.0
    grant_eur: float = 0.0

    @property
    def has_financial_significance(self) -> bool:
        """Носи ли дружеството публичен дълг или публични пари.

        По това се класифицира типът на връзката. Всяка от категориите е
        публично значим факт, затова всички участват еднакво.
        """
        return (
            self.nap_eur > 0
            or self.sigma_eur > 0
            or self.eu_eur > 0
            or self.dfz_eur > 0
            or self.grant_eur > 0
        )


@dataclass(slots=True)
class PersonProfile:
    """Обобщеният профил на едно лице в рамките на проучването."""

    key: str
    name: str
    egn: str | None
    gestapo_id: str | None
    roles: set[str] = field(default_factory=set)
    firm_eiks: list[str] = field(default_factory=list)
    seen_firms: set[str] = field(default_factory=set)
    firms_total: int = 0
    firms_active: int = 0
    firms_inactive: int = 0
    nap_bgn: float = 0.0
    nap_eur: float = 0.0
    nap_firms: int = 0
    sigma_eur: float = 0.0
    sigma_firms: int = 0
    eu_eur: float = 0.0
    dfz_eur: float = 0.0
    grant_eur: float = 0.0

    def add_firm(self, profile: FirmProfile) -> bool:
        """Прибавя дружество към профила. Връща False, ако вече е броено.

        Едно лице често заема повече от един слот в едно дружество (например
        Управител и Едноличен собственик). Без тази проверка дружеството и
        всичките му суми се броят по два пъти.
        """
        if profile.eik in self.seen_firms:
            return False
        self.seen_firms.add(profile.eik)
        self.firm_eiks.append(profile.eik)

        self.firms_total += 1
        self.firms_inactive += int(profile.inactive)
        self.firms_active += int(not profile.inactive)

        if profile.nap_eur > 0 or profile.nap_bgn > 0:
            self.nap_bgn += profile.nap_bgn
            self.nap_eur += profile.nap_eur
            self.nap_firms += 1
        if profile.sigma_eur > 0:
            self.sigma_eur += profile.sigma_eur
            self.sigma_firms += 1
        self.eu_eur += profile.eu_eur
        self.dfz_eur += profile.dfz_eur
        self.grant_eur += profile.grant_eur
        return True


@dataclass(slots=True)
class NetworkResult:
    """Готовата мрежа, преди да бъде записана."""

    run_id: int | None
    nodes: list[PersonProfile]
    edges: list[dict[str, object]]
    totals: dict[str, object]
    firm_profiles: dict[str, FirmProfile]


# ══════════════════════════════════════════════════════════════════════════════
# СЪБИРАНЕ НА ДАННИТЕ
# ══════════════════════════════════════════════════════════════════════════════
def build_firm_profiles(
    db: Session,
    project: Project,
    nap_list_id: int | None = None,
) -> dict[str, FirmProfile]:
    """Финансовият профил на всяко дружество в проучването."""
    debts = debts_for_project(db, project, nap_list_id)

    # populate_existing е задължително: сесията е с expire_on_commit=False и
    # без него обектите, останали от предишна стъпка в същата сесия, се връщат
    # с остарели колекции — включително празен списък с финансирания.
    firms = db.scalars(
        select(Firm)
        .join(ProjectFirm, ProjectFirm.firm_id == Firm.id)
        .where(ProjectFirm.project_id == project.id)
        .options(selectinload(Firm.grants))
        .execution_options(populate_existing=True)
    )

    profiles: dict[str, FirmProfile] = {}
    for firm in firms:
        profile = FirmProfile(
            eik=firm.eik,
            name=firm.name,
            inactive=is_inactive(firm.status),
            sigma_eur=float(firm.sigma_total_eur or 0.0) if firm.sigma_participates else 0.0,
        )
        if (debt := debts.get(firm.eik)) is not None:
            profile.nap_bgn = debt.amount_bgn
            profile.nap_eur = debt.amount_eur

        for grant in firm.grants:
            source = GRANT_BY_KEY.get(grant.source_key)
            if source is None:
                continue
            if source.category == CATEGORY_EU:
                profile.eu_eur += grant.amount_eur
            elif source.category == CATEGORY_DFZ:
                profile.dfz_eur += grant.amount_eur
            elif source.category == CATEGORY_GRANT:
                profile.grant_eur += grant.amount_eur

        profiles[firm.eik] = profile

    return profiles


def build_person_profiles(
    db: Session,
    project: Project,
    firm_profiles: dict[str, FirmProfile],
) -> tuple[dict[str, PersonProfile], dict[str, set[str]], int]:
    """Профилите на лицата и картата „ЕИК → ключове на лица".

    Връща (профили, ЕИК→лица, брой повторни слотове).
    """
    rows = db.execute(
        select(Participation, Firm)
        .join(Firm, Firm.id == Participation.firm_id)
        .join(ProjectFirm, ProjectFirm.firm_id == Firm.id)
        .where(ProjectFirm.project_id == project.id)
        .options(selectinload(Participation.person))
    ).all()

    profiles: dict[str, PersonProfile] = {}
    eik_to_persons: dict[str, set[str]] = defaultdict(set)
    duplicate_slots = 0

    for participation, firm in rows:
        firm_profile = firm_profiles.get(firm.eik)
        if firm_profile is None:
            continue
        person = participation.person
        key = person.key

        profile = profiles.get(key)
        if profile is None:
            profile = PersonProfile(
                key=key,
                name=person.name,
                egn=person.egn,
                gestapo_id=person.gestapo_id,
            )
            profiles[key] = profile

        if participation.role:
            profile.roles.add(participation.role)
        if not profile.add_firm(firm_profile):
            duplicate_slots += 1

        eik_to_persons[firm.eik].add(key)

    return profiles, eik_to_persons, duplicate_slots


# ══════════════════════════════════════════════════════════════════════════════
# ИЗГРАЖДАНЕ
# ══════════════════════════════════════════════════════════════════════════════
def build_network(
    db: Session,
    project: Project,
    min_firms: int | None = None,
    min_shared: int | None = None,
    nap_list_id: int | None = None,
    persist: bool = True,
) -> NetworkResult:
    """Изгражда мрежата и (по подразбиране) я записва като NetworkRun."""
    min_firms = min_firms if min_firms is not None else settings.min_firms
    min_shared = min_shared if min_shared is not None else settings.min_shared

    if nap_list_id is None:
        latest = latest_nap_list(db)
        nap_list_id = latest.id if latest is not None else None

    log.info(
        'Изграждане на мрежата за „%s" (MIN_FIRMS=%d, MIN_SHARED=%d)',
        project.name, min_firms, min_shared,
    )

    firm_profiles = build_firm_profiles(db, project, nap_list_id)
    person_profiles, eik_to_persons, duplicate_slots = build_person_profiles(
        db, project, firm_profiles
    )

    log.info('Дружества: %d · Лица: %d', len(firm_profiles), len(person_profiles))
    if duplicate_slots:
        log.info(
            '%d повторни слота (едно лице с няколко роли в едно дружество) — броени по веднъж',
            duplicate_slots,
        )

    # ── Ядро ─────────────────────────────────────────────────────────────────
    # Лице с едно или две участия почти винаги е случаен управител или
    # съдружник и присъствието му само зашумява картината.
    core = {k: p for k, p in person_profiles.items() if p.firms_total >= min_firms}
    log.info('В ядрото: %d · Изолирани: %d', len(core), len(person_profiles) - len(core))

    edges = _build_edges(core, eik_to_persons, firm_profiles, min_shared)
    totals = _build_totals(core, edges, firm_profiles, min_firms, min_shared, nap_list_id)

    result = NetworkResult(
        run_id=None,
        nodes=sorted(core.values(), key=lambda p: -p.firms_total),
        edges=edges,
        totals=totals,
        firm_profiles=firm_profiles,
    )

    if persist:
        result.run_id = _persist(db, project, result, min_firms, min_shared, nap_list_id)

    return result


def _build_edges(
    core: dict[str, PersonProfile],
    eik_to_persons: dict[str, set[str]],
    firm_profiles: dict[str, FirmProfile],
    min_shared: int,
) -> list[dict[str, object]]:
    """Връзките между лицата от ядрото.

    Едно общо дружество е твърде често съвпадение, за да значи нещо — затова
    се брои връзка едва от MIN_SHARED общи дружества нагоре.
    """
    shared: dict[tuple[str, str], set[str]] = defaultdict(set)
    financial: dict[tuple[str, str], set[str]] = defaultdict(set)
    sums: dict[tuple[str, str], dict[str, float]] = defaultdict(
        lambda: {'nap_bgn': 0.0, 'nap_eur': 0.0, 'sigma': 0.0, 'eu': 0.0, 'grant': 0.0}
    )

    for eik, person_keys in eik_to_persons.items():
        core_keys = sorted(k for k in person_keys if k in core)
        if len(core_keys) < 2:
            continue
        profile = firm_profiles[eik]
        is_financial = profile.has_financial_significance

        for pair in combinations(core_keys, 2):
            shared[pair].add(eik)
            if is_financial:
                financial[pair].add(eik)
                bucket = sums[pair]
                bucket['nap_bgn'] += profile.nap_bgn
                bucket['nap_eur'] += profile.nap_eur
                bucket['sigma'] += profile.sigma_eur
                bucket['eu'] += profile.eu_eur
                # ДФЗ влиза в „грантове" на ниво връзка, както и в стария изход.
                bucket['grant'] += profile.grant_eur + profile.dfz_eur

    edges: list[dict[str, object]] = []
    for (source, target), eiks in shared.items():
        total = len(eiks)
        if total < min_shared:
            continue
        financial_count = len(financial.get((source, target), ()))
        bucket = sums[(source, target)]
        edges.append({
            'source_key': source,
            'target_key': target,
            'source_label': core[source].name,
            'target_label': core[target].name,
            'weight': total,
            'shared_firms': total,
            'financial_firms': financial_count,
            'structural_firms': total - financial_count,
            'edge_type': edge_type(financial_count, total),
            'nap_bgn': round(bucket['nap_bgn'], 2),
            'nap_eur': round(bucket['nap_eur'], 2),
            'sigma_eur': round(bucket['sigma'], 2),
            'eu_eur': round(bucket['eu'], 2),
            'grant_eur': round(bucket['grant'], 2),
            'firm_eiks': sorted(eiks),
        })

    edges.sort(key=lambda e: (-e['weight'], -e['nap_eur']))

    by_type = {
        EDGE_FINANCIAL: sum(1 for e in edges if e['edge_type'] == EDGE_FINANCIAL),
        EDGE_MIXED: sum(1 for e in edges if e['edge_type'] == EDGE_MIXED),
        EDGE_STRUCTURAL: sum(1 for e in edges if e['edge_type'] == EDGE_STRUCTURAL),
    }
    log.info(
        'Ръбове: %d (Финансова=%d · Смесена=%d · Структурна=%d)',
        len(edges), by_type[EDGE_FINANCIAL], by_type[EDGE_MIXED], by_type[EDGE_STRUCTURAL],
    )
    if not edges:
        log.warning(
            'Няма нито една връзка: никои двама от %d души не делят поне %d общи '
            'дружества. Това не е грешка — провери обхвата, ако очакваш връзки.',
            len(core), min_shared,
        )
    return edges


def _build_totals(
    core: dict[str, PersonProfile],
    edges: list[dict[str, object]],
    firm_profiles: dict[str, FirmProfile],
    min_firms: int,
    min_shared: int,
    nap_list_id: int | None,
) -> dict[str, object]:
    """Обобщенията по УНИКАЛНА фирма — числата, които влизат в публикация.

    Сборът на профилите по участници НЕ е сборът по фирми: ако едно дружество
    има трима участници от ядрото, дългът му влиза в три профила. Затова
    обобщенията се смятат отделно, по уникален ЕИК.
    """
    core_eiks = {eik for profile in core.values() for eik in profile.firm_eiks}
    profiles = [firm_profiles[eik] for eik in core_eiks if eik in firm_profiles]

    def total(attribute: str) -> float:
        return round(sum(getattr(p, attribute) for p in profiles), 2)

    def count(attribute: str) -> int:
        return sum(1 for p in profiles if getattr(p, attribute) > 0)

    inactive_firms = sum(1 for p in profiles if p.inactive)

    return {
        'generated': datetime.now(UTC).strftime('%Y-%m-%d %H:%M:%S'),
        'min_firms': min_firms,
        'min_shared': min_shared,
        'bgn_eur_rate': settings.bgn_eur_rate,
        'nap_list_id': nap_list_id,
        'core_persons': len(core),
        'edges': len(edges),
        # Фирми — по уникален ЕИК
        'firms_unique': len(profiles),
        'firms_inactive': inactive_firms,
        'firms_active': len(profiles) - inactive_firms,
        # Участия — сборът на профилите (едно лице × една фирма)
        'participations': sum(p.firms_total for p in core.values()),
        'participations_inactive': sum(p.firms_inactive for p in core.values()),
        # Суми по уникални фирми
        'nap_lv': total('nap_bgn'),
        'nap_eur': total('nap_eur'),
        'nap_firms': count('nap_eur'),
        'sigma_eur': total('sigma_eur'),
        'sigma_firms': count('sigma_eur'),
        'eu_eur': total('eu_eur'),
        'eu_firms': count('eu_eur'),
        'dfz_eur': total('dfz_eur'),
        'dfz_firms': count('dfz_eur'),
        'grant_eur': total('grant_eur'),
        'grant_firms': count('grant_eur'),
        # Лица с ненулева стойност — за подзаглавията в доклада
        'persons_nap': sum(1 for p in core.values() if p.nap_eur > 0),
        'persons_sigma': sum(1 for p in core.values() if p.sigma_eur > 0),
        'persons_eu': sum(1 for p in core.values() if p.eu_eur > 0),
        'persons_dfz': sum(1 for p in core.values() if p.dfz_eur > 0),
        'persons_grant': sum(1 for p in core.values() if p.grant_eur > 0),
    }


def _persist(
    db: Session,
    project: Project,
    result: NetworkResult,
    min_firms: int,
    min_shared: int,
    nap_list_id: int | None,
) -> int:
    """Записва анализа заедно с праговете, с които е получен."""
    run = NetworkRun(
        project_id=project.id,
        nap_list_id=nap_list_id,
        min_firms=min_firms,
        min_shared=min_shared,
        bgn_eur_rate=settings.bgn_eur_rate,
        node_count=len(result.nodes),
        edge_count=len(result.edges),
        totals=result.totals,
    )
    db.add(run)
    db.flush()

    db.add_all(
        NetworkNode(
            run_id=run.id,
            person_key=profile.key,
            label=profile.name,
            egn=profile.egn,
            gestapo_id=profile.gestapo_id,
            group=person_group(profile.firms_total),
            firms_total=profile.firms_total,
            firms_active=profile.firms_active,
            firms_inactive=profile.firms_inactive,
            nap_bgn=round(profile.nap_bgn, 2),
            nap_eur=round(profile.nap_eur, 2),
            nap_firms=profile.nap_firms,
            sigma_eur=round(profile.sigma_eur, 2),
            sigma_firms=profile.sigma_firms,
            eu_eur=round(profile.eu_eur, 2),
            dfz_eur=round(profile.dfz_eur, 2),
            grant_eur=round(profile.grant_eur, 2),
            roles='; '.join(sorted(profile.roles)),
            firm_eiks=profile.firm_eiks,
        )
        for profile in result.nodes
    )
    db.add_all(NetworkEdge(run_id=run.id, **edge) for edge in result.edges)
    db.flush()

    log.info(
        'Записан анализ #%d: %d възела, %d ръба',
        run.id, run.node_count, run.edge_count,
    )
    return run.id


def get_run(db: Session, run_id: int) -> NetworkRun | None:
    return db.get(NetworkRun, run_id)


def latest_run(db: Session, project: Project) -> NetworkRun | None:
    """Последният анализ за проучването."""
    return db.scalar(
        select(NetworkRun)
        .where(NetworkRun.project_id == project.id)
        .order_by(NetworkRun.created_at.desc())
        .limit(1)
    )


def list_runs(db: Session, project: Project) -> list[NetworkRun]:
    return list(
        db.scalars(
            select(NetworkRun)
            .where(NetworkRun.project_id == project.id)
            .order_by(NetworkRun.created_at.desc())
        )
    )
