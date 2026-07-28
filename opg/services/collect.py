"""Обхождане на gestapo.bg — участници, роли и финансирания.

Заменя двата цикъла на стария opg.py:

    Цикъл 1 (depth=0)  дружествата от справката; пътьом събира вложените
    Цикъл 2 (depth=1)  вложените дружества, само едно ниво навътре

ВЪЗОБНОВЯВАНЕ. Старият скрипт презаписваше temp_processing.jsonl след всяко
дружество и при прекъсване продължаваше оттам. Тук същата роля играе колоната
firms.gestapo_checked_at: NULL значи „предстои". Прекъсване, рестарт на
worker-а или пренасрочване след rate limit продължават оттам, докъдето се е
стигнало, без нито един временен файл.
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from opg.config import settings
from opg.db.models import Firm, FirmGrant, Project, ProjectFirm
from opg.logging_utils import get_logger
from opg.services.persons import PersonResolver
from opg.services.projects import register_nested_firms
from opg.sources.errors import RateLimitedError
from opg.sources.gestapo import FirmSnapshot, GestapoClient

log = get_logger(__name__)

ProgressCallback = Callable[[int, int], None]


@dataclass(slots=True)
class CollectStats:
    """Резултат от едно обхождане."""

    total: int = 0
    processed: int = 0
    hits: int = 0
    misses: int = 0
    errors: int = 0
    nested_found: int = 0
    nested_skipped: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            'total': self.total,
            'processed': self.processed,
            'hits': self.hits,
            'misses': self.misses,
            'errors': self.errors,
            'nested_found': self.nested_found,
            'nested_skipped': self.nested_skipped,
        }


def pending_firms(
    db: Session,
    project: Project,
    depth: int | None = None,
    force: bool = False,
) -> list[Firm]:
    """Дружествата, които предстои да бъдат проверени.

    force=True връща всички — за повторно обхождане, когато източникът е
    обновил данните си.
    """
    query = (
        select(Firm)
        .join(ProjectFirm, ProjectFirm.firm_id == Firm.id)
        .where(ProjectFirm.project_id == project.id)
    )
    if depth is not None:
        query = query.where(ProjectFirm.depth == depth)
    if not force:
        query = query.where(Firm.gestapo_checked_at.is_(None))
    return list(db.scalars(query.order_by(Firm.name)))


def collect_gestapo(
    db: Session,
    project: Project,
    depth: int = 0,
    force: bool = False,
    limit: int | None = None,
    collect_nested: bool | None = None,
    progress: ProgressCallback | None = None,
    client: GestapoClient | None = None,
) -> CollectStats:
    """Обхожда дружествата на дадена дълбочина.

    collect_nested по подразбиране е включено само за depth=0 — вложените
    фирми се събират в Цикъл 1 и се обработват в Цикъл 2 без по-нататъшно
    разклоняване.

    Хвърля RateLimitedError, ако източникът ни спре. Задачата в Celery я
    прихваща и се пренасрочва; напредъкът вече е в базата.
    """
    if collect_nested is None:
        collect_nested = depth == 0

    firms = pending_firms(db, project, depth=depth, force=force)
    if limit is not None:
        firms = firms[:limit]

    stats = CollectStats(total=len(firms))
    if not firms:
        log.info('Няма непроверени дружества на ниво %d.', depth)
        return stats

    log.info('Ниво %d: %d дружества за проверка.', depth, len(firms))
    resolver = PersonResolver(db)
    owns_client = client is None
    client = client or GestapoClient()

    try:
        for firm in firms:
            try:
                snapshot = client.fetch_firm(firm.eik)
            except RateLimitedError:
                db.commit()  # запазваме напредъка, преди да се откажем
                log.warning('Блокирани сме от източника след %d дружества.', stats.processed)
                raise

            _apply_snapshot(firm, snapshot, resolver)

            if snapshot.result == 'hit':
                stats.hits += 1
                if collect_nested:
                    found, skipped = register_nested_firms(
                        db, project, firm, snapshot.nested_firms
                    )
                    stats.nested_found += found
                    stats.nested_skipped += skipped
            elif snapshot.result == 'miss':
                stats.misses += 1
            else:
                stats.errors += 1

            stats.processed += 1
            if progress is not None:
                progress(stats.processed, stats.total)

            if stats.processed % settings.checkpoint_every == 0:
                db.commit()
                log.info('Записан напредък: %d/%d', stats.processed, stats.total)

            time.sleep(settings.request_sleep)
    finally:
        db.commit()
        if owns_client:
            client.close()

    resolver.log_stats()
    log.info(
        'Ниво %d готово: %d намерени · %d ненамерени · %d грешки · %d вложени фирми',
        depth, stats.hits, stats.misses, stats.errors, stats.nested_found,
    )
    return stats


def _apply_snapshot(
    firm: Firm,
    snapshot: FirmSnapshot,
    resolver: PersonResolver,
) -> None:
    """Записва резултата от едно посещение върху дружеството.

    ЗАЩИТА НА ДАННИТЕ: ако източникът не върне наименование или не върне нито
    един участник, вече записаните данни се запазват. Мълчанието на източника
    не е основание да се изтрие това, което Сиела е видяла.
    """
    firm.gestapo_checked_at = datetime.now(UTC)
    firm.gestapo_result = snapshot.result

    if snapshot.result != 'hit':
        firm.gestapo_error = snapshot.error
        if snapshot.result == 'miss' and not firm.status:
            firm.status = 'не е намерен в gestapo'
        return

    firm.gestapo_error = None
    if snapshot.name:
        firm.name = snapshot.name[:512]
    if snapshot.status:
        firm.status = snapshot.status

    # ── Участници ────────────────────────────────────────────────────────────
    # Сливаме, а не заместваме: заварените от Сиела носят ЕГН, което gestapo
    # не дава, а gestapo носи person_id и роля, които Сиела не дава.
    for scraped in snapshot.persons:
        person = resolver.resolve(name=scraped.name, gestapo_id=scraped.person_id)
        resolver.link(
            firm.id,
            person,
            role=scraped.role,
            org_count=scraped.org_count,
            source='gestapo',
        )

    # ── Финансирания ─────────────────────────────────────────────────────────
    # Изтриваме старите редове за това дружество и записваме новите — така
    # изчезналото финансиране наистина изчезва при повторна проверка.
    #
    # Работим през firm.grants, а не с db.add(FirmGrant(firm_id=...)): сесията
    # е с expire_on_commit=False, така че веднъж заредената колекция не се
    # опреснява и новите редове остават невидими за същата сесия. Точно това
    # изяждаше сумите по финансиранията при изграждането на мрежата.
    existing = {grant.source_key: grant for grant in firm.grants}
    for grant in snapshot.grants:
        row = existing.pop(grant.source_key, None)
        if row is None:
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
    for stale in existing.values():
        firm.grants.remove(stale)

    firm.grants_total_eur = snapshot.grants_total_eur or None
