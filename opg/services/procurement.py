"""Проверка за обществени поръчки в sigma.midt.bg.

Заменя sigma_check.py. Възобновяването пак е свойство на базата:
firms.sigma_checked_at IS NULL значи „предстои".
"""
from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from opg.config import settings
from opg.db.models import Firm, Project, ProjectFirm
from opg.logging_utils import get_logger
from opg.sources.errors import RateLimitedError
from opg.sources.sigma import SigmaClient

log = get_logger(__name__)

ProgressCallback = Callable[[int, int], None]


@dataclass(slots=True)
class ProcurementStats:
    total: int = 0
    processed: int = 0
    hits: int = 0
    misses: int = 0
    errors: int = 0

    def as_dict(self) -> dict[str, int]:
        return {
            'total': self.total,
            'processed': self.processed,
            'hits': self.hits,
            'misses': self.misses,
            'errors': self.errors,
        }


def pending_firms(db: Session, project: Project, force: bool = False) -> list[Firm]:
    """Дружествата, за които още няма проверка за поръчки."""
    query = (
        select(Firm)
        .join(ProjectFirm, ProjectFirm.firm_id == Firm.id)
        .where(ProjectFirm.project_id == project.id)
    )
    if not force:
        query = query.where(Firm.sigma_checked_at.is_(None))
    return list(db.scalars(query.order_by(Firm.name)))


def collect_procurement(
    db: Session,
    project: Project,
    force: bool = False,
    limit: int | None = None,
    progress: ProgressCallback | None = None,
    client: SigmaClient | None = None,
) -> ProcurementStats:
    """Проверява всяко дружество за спечелени обществени поръчки."""
    firms = pending_firms(db, project, force=force)
    if limit is not None:
        firms = firms[:limit]

    stats = ProcurementStats(total=len(firms))
    if not firms:
        log.info('Няма непроверени дружества за обществени поръчки.')
        return stats

    log.info('%d дружества за проверка в sigma.midt.bg.', len(firms))
    owns_client = client is None
    client = client or SigmaClient()
    if owns_client:
        client.start()

    try:
        for firm in firms:
            try:
                snapshot = client.fetch(firm.eik)
            except RateLimitedError:
                db.commit()
                log.warning('Блокирани сме от sigma след %d дружества.', stats.processed)
                raise

            firm.sigma_checked_at = datetime.now(UTC)
            firm.sigma_url = snapshot.url or None

            if snapshot.result == 'hit':
                firm.sigma_participates = True
                firm.sigma_total_eur = snapshot.total_eur
                firm.sigma_contracts = snapshot.contracts
                firm.sigma_institutions = snapshot.institutions
                firm.sigma_sector = snapshot.sector or None
                firm.sigma_period = snapshot.period or None
                firm.sigma_error = None
                stats.hits += 1
                log.info(
                    '✔ %s %s — %s € · %s договора',
                    firm.eik, firm.name[:40],
                    f'{snapshot.total_eur:,.0f}' if snapshot.total_eur else '?',
                    snapshot.contracts if snapshot.contracts is not None else '?',
                )
            elif snapshot.result == 'miss':
                firm.sigma_participates = False
                firm.sigma_error = None
                stats.misses += 1
            else:
                # Грешката се помни, но checked_at също се вдига — иначе
                # едно недостъпно дружество блокира целия обход завинаги.
                firm.sigma_participates = None
                firm.sigma_error = snapshot.error
                stats.errors += 1
                log.error('✖ %s: %s', firm.eik, snapshot.error)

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
            client.quit()

    log.info(
        'Готово: %d с поръчки · %d без · %d грешки',
        stats.hits, stats.misses, stats.errors,
    )
    return stats
