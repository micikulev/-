"""Събиране през справочното API — дружества, лица, ЗДДС и плащания по СЕБРА.

Стои до collect.py (gestapo) и procurement.py (sigma) и работи по същите две
правила:

    · ВЪЗОБНОВЯВАНЕ е свойство на схемата. firms.registry_checked_at IS NULL
      значи „предстои"; същото за sebra_checked_at. Няма временни файлове.
    · БЛОКИРАНЕ не се спи в процеса. RateLimitedError излиза навън и задачата
      в Celery се пренасрочва.

Разликата с другите два източника е групирането: една заявка носи отговор за
до 200 дружества, вместо по едно посещение на дружество. Затова напредъкът се
записва на група, а не през определен брой дружества.

Не заменя gestapo: сумите по финансиранията оттам са пълни, а тукашните — не
(виж FUNDING_AMOUNT_FIELDS в opg/sources/companyinfo/registry.py). Двата
източника се допълват и могат да се пускат в произволен ред.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from opg.config import settings
from opg.db.models import Firm, FirmGrant, Project, ProjectFirm
from opg.logging_utils import get_logger
from opg.normalize import clean_firm_name, is_placeholder_name
from opg.services.persons import PersonResolver
from opg.services.projects import register_nested_firms
from opg.sources.companyinfo import (
    MAX_BULK_ITEMS,
    CompanyInfoClient,
    RegistrySnapshot,
    SebraRecord,
    parse_company,
    parse_sebra,
)
from opg.sources.companyinfo.registry import PersonRecord, parse_person_record
from opg.sources.errors import RateLimitedError, SourceError

log = get_logger(__name__)

ProgressCallback = Callable[[int, int], None]

# Колко ЕИК да се подават наведнъж при филтриране по списък. Таван откъм API-то
# няма — това пази заявката в разумен размер при проучване с хиляди дружества.
EIK_FILTER_CHUNK = 500

# Източникът на участията, записани оттук. Вижда се в participations.source.
PARTICIPATION_SOURCE = 'registry'


@dataclass(slots=True)
class RegistryStats:
    """Резултат от едно обхождане на регистъра."""

    total: int = 0
    processed: int = 0
    hits: int = 0
    misses: int = 0
    blocked: int = 0
    errors: int = 0
    persons_linked: int = 0
    vat_registered: int = 0
    nested_found: int = 0
    nested_skipped: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            'total': self.total,
            'processed': self.processed,
            'hits': self.hits,
            'misses': self.misses,
            'blocked': self.blocked,
            'errors': self.errors,
            'persons_linked': self.persons_linked,
            'vat_registered': self.vat_registered,
            'nested_found': self.nested_found,
            'nested_skipped': self.nested_skipped,
        }


@dataclass(slots=True)
class SebraStats:
    """Резултат от проверката за плащания от държавния бюджет."""

    total: int = 0
    processed: int = 0
    hits: int = 0
    misses: int = 0
    ambiguous: int = 0
    total_eur: float = 0.0
    data_through: str = ''

    def as_dict(self) -> dict[str, object]:
        return {
            'total': self.total,
            'processed': self.processed,
            'hits': self.hits,
            'misses': self.misses,
            'ambiguous': self.ambiguous,
            'total_eur': self.total_eur,
            'data_through': self.data_through,
        }


# ══════════════════════════════════════════════════════════════════════════════
# ДРУЖЕСТВА, ЛИЦА И ЗДДС
# ══════════════════════════════════════════════════════════════════════════════
def pending_registry_firms(
    db: Session,
    project: Project,
    force: bool = False,
) -> list[Firm]:
    """Дружествата, които предстои да бъдат проверени в регистъра.

    populate_existing не е излишно: сесията е с expire_on_commit=False и ако в
    същата сесия преди това е минало обхождане на gestapo, вече заредената
    колекция с финансирания се връща остаряла — с нея сумата по дружеството би
    се преизчислила върху непълни данни.
    """
    query = (
        select(Firm)
        .join(ProjectFirm, ProjectFirm.firm_id == Firm.id)
        .where(ProjectFirm.project_id == project.id)
        .options(selectinload(Firm.grants))
        .execution_options(populate_existing=True)
    )
    if not force:
        query = query.where(Firm.registry_checked_at.is_(None))
    return list(db.scalars(query.order_by(Firm.name)))


def collect_registry(
    db: Session,
    project: Project,
    force: bool = False,
    limit: int | None = None,
    collect_nested: bool = True,
    progress: ProgressCallback | None = None,
    client: CompanyInfoClient | None = None,
) -> RegistryStats:
    """Взема данните за дружествата на проучването от регистъра.

    Пуска се на групи. Ако цяла група се върне блокирана, хвърля
    RateLimitedError: това значи, че източникът зад API-то ни е спрял, а не че
    дружествата ги няма.
    """
    firms = pending_registry_firms(db, project, force=force)
    if limit is not None:
        firms = firms[:limit]

    stats = RegistryStats(total=len(firms))
    if not firms:
        log.info('Няма непроверени дружества за справочното API.')
        return stats

    batch_size = max(1, min(settings.companyinfo_batch_size, MAX_BULK_ITEMS))
    log.info(
        '%d дружества за проверка в регистъра, на групи по %d.',
        len(firms), batch_size,
    )

    resolver = PersonResolver(db)
    owns_client = client is None
    client = client or CompanyInfoClient()
    # Справките по лице се повтарят: едно и също лице участва в много от
    # дружествата на проучването. Кешът пази по една заявка на лице, не на
    # участие.
    person_cache: dict[str, PersonRecord | None] = {}

    try:
        for start in range(0, len(firms), batch_size):
            batch = firms[start:start + batch_size]
            results = client.resolve_bulk([{'eik': firm.eik} for firm in batch])

            blocked_in_batch = 0
            for firm, item in zip(batch, results, strict=True):
                snapshot = parse_company(item)
                _apply_registry_snapshot(firm, snapshot, resolver, client, person_cache, stats)
                blocked_in_batch += _count_result(
                    db, project, firm, snapshot, stats, collect_nested
                )

                stats.processed += 1
                if progress is not None:
                    progress(stats.processed, stats.total)

            # Цялата група блокирана значи спрян достъп, а не липсващи данни.
            # Записваме дотук и оставяме задачата да бъде пренасрочена;
            # блокираните дружества остават непроверени и се хващат наново.
            if blocked_in_batch == len(batch):
                db.commit()
                raise RateLimitedError(
                    'Източникът зад справочното API е ограничил достъпа',
                    retry_after=settings.rate_limit_wait,
                )

            db.commit()
            log.info('Записан напредък: %d/%d', stats.processed, stats.total)
    finally:
        db.commit()
        if owns_client:
            client.close()

    resolver.log_stats()
    log.info(
        'Регистър: %d намерени · %d ненамерени · %d блокирани · %d грешки · '
        '%d вложени фирми',
        stats.hits, stats.misses, stats.blocked, stats.errors, stats.nested_found,
    )
    return stats


def _count_result(
    db: Session,
    project: Project,
    firm: Firm,
    snapshot: RegistrySnapshot,
    stats: RegistryStats,
    collect_nested: bool,
) -> int:
    """Отчита изхода за едно дружество. Връща 1, ако е било блокирано."""
    if snapshot.result == 'hit':
        stats.hits += 1
        if collect_nested:
            found, skipped = register_nested_firms(db, project, firm, snapshot.nested_firms)
            stats.nested_found += found
            stats.nested_skipped += skipped
        return 0
    if snapshot.result == 'miss':
        stats.misses += 1
        return 0
    if snapshot.result == 'blocked':
        stats.blocked += 1
        return 1
    stats.errors += 1
    return 0


def _apply_registry_snapshot(
    firm: Firm,
    snapshot: RegistrySnapshot,
    resolver: PersonResolver,
    client: CompanyInfoClient,
    person_cache: dict[str, PersonRecord | None],
    stats: RegistryStats,
) -> None:
    """Записва резултата от една справка върху дружеството.

    ЗАЩИТА НА ДАННИТЕ, както при gestapo: мълчанието на източника не изтрива
    вече записаното. Блокираното дружество остава без registry_checked_at, за
    да бъде проверено наново.
    """
    firm.registry_result = snapshot.result
    firm.registry_source = snapshot.source or None

    if snapshot.result == 'blocked':
        firm.registry_error = snapshot.error
        return

    firm.registry_checked_at = datetime.now(UTC)

    if snapshot.result != 'hit':
        firm.registry_error = snapshot.error
        return

    firm.registry_error = None

    # По-дългото наименование печели — същото правило като при upsert_firm.
    # Регистърът дава наименованието без правната форма, а вече записаното
    # („ФИРМА ЕООД") е по-пълно за четене в изнесените файлове. Изключение е
    # запушалката: ЕИК на мястото на името отстъпва на всяко истинско име.
    name = clean_firm_name(snapshot.name)[:512]
    if name and (is_placeholder_name(firm.name, firm.eik) or len(name) > len(firm.name or '')):
        firm.name = name
    if snapshot.status:
        firm.status = snapshot.status
    if snapshot.legal_form:
        firm.legal_form = snapshot.legal_form

    # ── ЗДДС ─────────────────────────────────────────────────────────────────
    if snapshot.vat_registered is not None:
        firm.vat_registered = snapshot.vat_registered
        stats.vat_registered += int(snapshot.vat_registered)
    if snapshot.vat_number:
        firm.vat_number = snapshot.vat_number
    if snapshot.vat_status:
        firm.vat_status = snapshot.vat_status

    # ── Вписани лица ─────────────────────────────────────────────────────────
    for entry in snapshot.persons:
        person = resolver.resolve(name=entry.name, registry_indent=entry.indent)
        resolver.link(
            firm.id,
            person,
            role=entry.role,
            org_count=_org_count(entry.indent, client, person_cache),
            source=PARTICIPATION_SOURCE,
        )
        stats.persons_linked += 1

    # ── Финансирания ─────────────────────────────────────────────────────────
    # За разлика от gestapo тук НЕ се трият останалите редове. Оттук идват
    # сумите само на част от финансиращите, а изтриването би изяло това, което
    # обхождането на gestapo вече е записало.
    existing = {grant.source_key: grant for grant in firm.grants}
    for grant in snapshot.grants:
        row = existing.get(grant.source_key)
        if row is None:
            # През relationship, не с db.add(FirmGrant(firm_id=...)): сесията е
            # с expire_on_commit=False и добавеният отвън ред остава невидим за
            # същата сесия. Точно това изяждаше сумите при изграждане на мрежата.
            firm.grants.append(
                FirmGrant(
                    source_key=grant.source_key,
                    amount_eur=grant.amount_eur,
                    project_count=grant.project_count,
                )
            )
        else:
            row.amount_eur = grant.amount_eur
            row.project_count = grant.project_count
            row.collected_at = datetime.now(UTC)
    if snapshot.grants:
        firm.grants_total_eur = round(
            sum(g.amount_eur for g in firm.grants), 2
        ) or None

    # ── Плащания по СЕБРА ────────────────────────────────────────────────────
    if snapshot.sebra is not None:
        _apply_sebra(firm, snapshot.sebra)


def _org_count(
    indent: str | None,
    client: CompanyInfoClient,
    cache: dict[str, PersonRecord | None],
) -> int | None:
    """В колко дружества участва лицето, ако справката по лице е включена.

    Изключена е по подразбиране: струва по една заявка на лице и стойността ѝ
    е информативна — обхватът на проучването не се разширява от нея.
    """
    if not settings.companyinfo_person_graph or not indent:
        return None
    if indent not in cache:
        try:
            cache[indent] = parse_person_record(client.person(indent))
        except SourceError as exc:
            # Липсата на брой участия не е основание да се провали обхождането.
            log.debug('Справката по лице не успя: %s', exc)
            cache[indent] = None
    record = cache[indent]
    return record.company_count if record is not None else None


# ══════════════════════════════════════════════════════════════════════════════
# ПЛАЩАНИЯ ОТ ДЪРЖАВНИЯ БЮДЖЕТ (СЕБРА)
# ══════════════════════════════════════════════════════════════════════════════
def pending_sebra_firms(db: Session, project: Project, force: bool = False) -> list[Firm]:
    """Дружествата, за които още няма проверка за плащания по СЕБРА."""
    query = (
        select(Firm)
        .join(ProjectFirm, ProjectFirm.firm_id == Firm.id)
        .where(ProjectFirm.project_id == project.id)
    )
    if not force:
        query = query.where(Firm.sebra_checked_at.is_(None))
    return list(db.scalars(query.order_by(Firm.name)))


def collect_sebra(
    db: Session,
    project: Project,
    force: bool = False,
    limit: int | None = None,
    progress: ProgressCallback | None = None,
    client: CompanyInfoClient | None = None,
) -> SebraStats:
    """Проверява колко е платила държавата на дружествата от проучването.

    Отговорът съдържа само дружествата с намерено плащане. Липсата на ЕИК в
    него значи, че плащане не е могло да бъде свързано с дружеството — не че
    такова няма: подаването не носи ЕИК и свързването е по наименование.
    """
    firms = pending_sebra_firms(db, project, force=force)
    if limit is not None:
        firms = firms[:limit]

    stats = SebraStats(total=len(firms))
    if not firms:
        log.info('Няма непроверени дружества за плащания по СЕБРА.')
        return stats

    by_eik = {firm.eik: firm for firm in firms}
    owns_client = client is None
    client = client or CompanyInfoClient()
    checked_at = datetime.now(UTC)

    try:
        for chunk in _chunks(list(by_eik), EIK_FILTER_CHUNK):
            payload = client.sebra_payments(eiks=chunk)
            records, data_through = parse_sebra(payload)
            if data_through:
                stats.data_through = data_through

            found: set[str] = set()
            for record in records:
                firm = by_eik.get(record.eik)
                if firm is None:
                    continue
                _apply_sebra(firm, record, checked_at=checked_at)
                found.add(record.eik)
                stats.hits += 1
                stats.ambiguous += int(record.is_ambiguous)
                stats.total_eur = round(stats.total_eur + record.total_combined_eur, 2)

            # Дружествата без плащане също се отбелязват като проверени, иначе
            # всяко следващо пускане ги пита наново до края на времето.
            for eik in chunk:
                if eik not in found:
                    firm = by_eik[eik]
                    firm.sebra_checked_at = checked_at
                    firm.sebra_total_eur = 0.0
                    firm.sebra_total_bgn = 0.0
                    firm.sebra_payments = 0
                    stats.misses += 1

            stats.processed += len(chunk)
            if progress is not None:
                progress(stats.processed, stats.total)
            db.commit()
    finally:
        db.commit()
        if owns_client:
            client.close()

    log.info(
        'СЕБРА: %d с плащания (%s €) · %d без · %d по несигурно съвпадение · данни до %s',
        stats.hits,
        f'{stats.total_eur:,.0f}',
        stats.misses,
        stats.ambiguous,
        stats.data_through or 'неизвестна дата',
    )
    return stats


def _apply_sebra(
    firm: Firm,
    record: SebraRecord,
    checked_at: datetime | None = None,
) -> None:
    """Записва плащанията по СЕБРА върху дружеството.

    Извиква се от два пътя: покрай справката за регистъра (когато
    OPG_COMPANYINFO_INCLUDE_SEBRA е включено) и от collect_sebra. И двата
    вдигат sebra_checked_at, тоест дружество, минало през първия, няма да бъде
    питано втори път — а с force=True ще бъде.
    """
    firm.sebra_checked_at = checked_at or datetime.now(UTC)
    firm.sebra_total_eur = record.total_eur
    firm.sebra_total_bgn = record.total_bgn
    firm.sebra_payments = record.payments
    firm.sebra_first_date = record.first_date or None
    firm.sebra_last_date = record.last_date or None
    firm.sebra_match_type = record.match_type or None


def _chunks(items: Sequence[str], size: int) -> list[list[str]]:
    return [list(items[i:i + size]) for i in range(0, len(items), size)]
