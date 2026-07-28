"""Проследяване, прекратяване и изчистване на дългите задачи."""
from __future__ import annotations

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from opg.api.deps import get_db
from opg.api.schemas import JobOut, PurgeResult
from opg.db.models import Job, Project
from opg.logging_utils import get_logger

log = get_logger(__name__)

router = APIRouter(prefix='/jobs', tags=['задачи'])

# Задача в тези състояния е приключила и записът ѝ може да се трие безопасно.
FINISHED_STATES = frozenset({'done', 'failed', 'cancelled'})

NOT_FOUND = 'Няма такава задача'


@router.get('', response_model=list[JobOut], summary='Последните задачи')
def list_jobs(
    db: Session = Depends(get_db),
    project_slug: str | None = Query(None),
    kind: str | None = Query(None, description='collect_gestapo, collect_sigma, ...'),
    state: str | None = Query(None, description='pending, running, rate_limited, done, failed'),
    limit: int = Query(50, ge=1, le=500),
) -> list[Job]:
    query = select(Job)
    if project_slug:
        query = query.join(Project, Project.id == Job.project_id).where(
            Project.slug == project_slug
        )
    if kind:
        query = query.where(Job.kind == kind)
    if state:
        query = query.where(Job.state == state)
    return list(db.scalars(query.order_by(Job.created_at.desc()).limit(limit)))


@router.get('/{job_id}', response_model=JobOut, summary='Една задача')
def get_job(job_id: int, db: Session = Depends(get_db)) -> Job:
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)
    return job


@router.get('/by-task/{celery_id}', response_model=JobOut, summary='Задача по Celery идентификатор')
def get_job_by_celery_id(celery_id: str, db: Session = Depends(get_db)) -> Job:
    """Отговорът при пускане връща task_id — с него се пита оттук."""
    job = db.scalar(select(Job).where(Job.celery_id == celery_id))
    if job is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail='Задачата още не е започнала или идентификаторът е грешен',
        )
    return job


@router.get('/stats/summary', summary='Обобщение по състояние')
def job_summary(db: Session = Depends(get_db)) -> dict[str, int]:
    rows = db.execute(select(Job.state, func.count(Job.id)).group_by(Job.state)).all()
    return {state: count for state, count in rows}


# ══════════════════════════════════════════════════════════════════════════════
# ПРЕКРАТЯВАНЕ И ИЗЧИСТВАНЕ
# ══════════════════════════════════════════════════════════════════════════════
@router.post('/{job_id}/cancel', response_model=JobOut, summary='Прекратява текуща задача')
def cancel_job(job_id: int, db: Session = Depends(get_db)) -> Job:
    """Спира задача, която още работи или чака на опашката.

    Прекратяването не губи свършеното: напредъкът е в базата (проверените
    дружества имат попълнено checked_at), така че повторното пускане продължава
    оттам, докъдето се е стигнало.
    """
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)

    if job.state in FINISHED_STATES:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f'Задачата вече е приключила ({job.state}) — няма какво да се прекрати',
        )

    if job.celery_id:
        from opg.tasks.celery_app import celery_app

        # terminate=True е нужен, защото обхождането спи между заявките и без
        # сигнал не проверява дали е отменено.
        celery_app.control.revoke(job.celery_id, terminate=True, signal='SIGTERM')
        log.info('Прекратена задача %s (%s)', job.celery_id, job.kind)

    job.state = 'cancelled'
    job.finished_at = datetime.now(UTC)
    job.message = 'Прекратена от потребителя.'
    db.flush()
    return job


@router.delete(
    '/{job_id}',
    status_code=status.HTTP_204_NO_CONTENT,
    summary='Изтрива записа на приключила задача',
)
def delete_job(
    job_id: int,
    force: bool = Query(
        False,
        description='Изтрива и незавършена задача. Самата задача не се спира — '
                    'първо я прекрати с POST /jobs/{id}/cancel.',
    ),
    db: Session = Depends(get_db),
) -> None:
    """Маха реда от списъка. Данните, които задачата е събрала, остават.

    Записът в jobs е само дневник на изпълнението — дружествата, лицата и
    анализите не зависят от него.
    """
    job = db.get(Job, job_id)
    if job is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=NOT_FOUND)

    if job.state not in FINISHED_STATES and not force:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f'Задачата още е в състояние „{job.state}". Прекрати я с '
                f'POST /jobs/{job_id}/cancel или ползвай ?force=true.'
            ),
        )

    db.delete(job)


@router.delete('', response_model=PurgeResult, summary='Изчиства приключилите задачи')
def purge_jobs(
    project_slug: str | None = Query(None, description='Само за едно проучване'),
    kind: str | None = Query(None),
    state: str | None = Query(
        None,
        description='Само едно състояние. По подразбиране — всички приключили.',
    ),
    db: Session = Depends(get_db),
) -> PurgeResult:
    """Трие наведнъж записите на приключилите задачи.

    Текущите задачи никога не се пипат — за тях е /jobs/{id}/cancel.
    """
    query = select(Job).where(Job.state.in_(FINISHED_STATES))

    if state:
        if state not in FINISHED_STATES:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f'Състоянието „{state}" не е приключило. Възможни: {sorted(FINISHED_STATES)}',
            )
        query = query.where(Job.state == state)
    if project_slug:
        query = query.join(Project, Project.id == Job.project_id).where(
            Project.slug == project_slug
        )
    if kind:
        query = query.where(Job.kind == kind)

    jobs = list(db.scalars(query))
    for job in jobs:
        db.delete(job)

    log.info('Изчистени %d приключили задачи', len(jobs))
    return PurgeResult(deleted=len(jobs))
