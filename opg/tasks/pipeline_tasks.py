"""Задачите на конвейера.

Всяка задача води запис в таблицата jobs. Напредъкът се пази в базата, а не
само в резултата на Celery, защото обхожданията траят часове и трябва да
преживяват рестарт на worker-а и на брокера.

При блокиране от източник задачата се пренасрочва (RateLimitedError носи
колко да се изчака), вместо да държи процеса зает в sleep. Продължаването е
безопасно: вече проверените дружества имат попълнено checked_at и се пропускат.
"""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

from celery import Task
from sqlalchemy.orm import Session

from opg.db.base import session_scope
from opg.db.models import Job, Project
from opg.logging_utils import get_logger
from opg.services import nap as nap_service
from opg.services import network as network_service
from opg.services.pipeline import OPGPipeline
from opg.services.projects import get_project
from opg.sources.errors import RateLimitedError
from opg.tasks.celery_app import celery_app

log = get_logger(__name__)

# Пренасрочваме неограничено — блокирането е временно състояние, не грешка.
MAX_RATE_LIMIT_RETRIES = None


@contextmanager
def job_record(
    db: Session,
    kind: str,
    celery_id: str | None,
    project: Project | None = None,
    params: dict | None = None,
) -> Iterator[Job]:
    """Създава или продължава запис в jobs около изпълнението на задача."""
    job = None
    if celery_id:
        job = db.query(Job).filter(Job.celery_id == celery_id).one_or_none()
    if job is None:
        job = Job(
            celery_id=celery_id,
            kind=kind,
            project_id=project.id if project else None,
            params=params or {},
        )
        db.add(job)

    job.state = 'running'
    job.message = None
    if job.started_at is None:
        job.started_at = datetime.now(UTC)
    db.commit()

    try:
        yield job
    except RateLimitedError as exc:
        job.state = 'rate_limited'
        job.message = f'{exc} — ново опитване след {exc.retry_after // 60} мин.'
        db.commit()
        raise
    except Exception as exc:
        job.state = 'failed'
        job.message = str(exc)[:2000]
        job.finished_at = datetime.now(UTC)
        db.commit()
        log.exception('Задача %s се провали', kind)
        raise
    else:
        job.state = 'done'
        job.finished_at = datetime.now(UTC)
        db.commit()


def _progress_writer(db: Session, job: Job):
    """Връща callback, който записва напредъка на всяка стъпка."""

    def report(processed: int, total: int) -> None:
        job.processed = processed
        job.total = total
        # Записваме без commit — commit-ът идва от checkpoint-а на самата
        # стъпка, за да не правим по една транзакция на дружество.
        db.flush()

    return report


def _require_project(db: Session, slug: str) -> Project:
    project = get_project(db, slug)
    if project is None:
        raise LookupError(f'Няма проучване с машинно име {slug!r}')
    return project


# ══════════════════════════════════════════════════════════════════════════════
# ВНАСЯНЕ
# ══════════════════════════════════════════════════════════════════════════════
@celery_app.task(bind=True, name='opg.tasks.ingest_file')
def ingest_file_task(
    self: Task,
    project_slug: str,
    file_path: str,
    include_state_eiks: list[str] | None = None,
) -> dict:
    """Внася справка за фирмени взаимосвързаности."""
    with session_scope() as db:
        project = _require_project(db, project_slug)
        params = {'file': file_path, 'include_state_eiks': include_state_eiks or []}
        with job_record(db, 'ingest', self.request.id, project, params) as job:
            pipeline = OPGPipeline(db, project)
            stats = pipeline.ingest(Path(file_path), set(include_state_eiks or []))
            job.result = stats.as_dict()
            job.succeeded = stats.firms_seen
            return job.result


@celery_app.task(bind=True, name='opg.tasks.import_nap')
def import_nap_task(
    self: Task,
    file_path: str,
    replace: bool = True,
    force: bool = False,
) -> dict:
    """Внася публикация на списъка на длъжниците към НАП от качен файл."""
    with (
        session_scope() as db,
        job_record(db, 'import_nap', self.request.id, None, {'file': file_path}) as job,
    ):
        stats = nap_service.import_debtor_list(
            db, Path(file_path), replace=replace, force=force
        )
        job.result = stats.as_dict()
        job.total = job.processed = job.succeeded = stats.imported
        return job.result


@celery_app.task(bind=True, name='opg.tasks.sync_nap')
def sync_nap_task(self: Task, force: bool = False) -> dict:
    """Взема списъка на длъжниците през справочното API, вместо от файл.

    Тегли САМО ако публикацията отсреща е по-нова от внесената — виж
    nap_service.sync_debtors. Затова е безопасна и като повтаряща се задача.
    """
    with (
        session_scope() as db,
        job_record(db, 'sync_nap', self.request.id, None, {'force': force}) as job,
    ):
        result = nap_service.sync_debtors(db, force=force)
        job.result = result.as_dict()
        imported = result.stats.imported if result.stats is not None else 0
        job.total = job.processed = job.succeeded = imported
        job.message = result.reason
        return job.result


# ══════════════════════════════════════════════════════════════════════════════
# ОБХОЖДАНЕ
# ══════════════════════════════════════════════════════════════════════════════
@celery_app.task(bind=True, name='opg.tasks.collect_gestapo')
def collect_gestapo_task(
    self: Task,
    project_slug: str,
    depth: int = 0,
    force: bool = False,
    limit: int | None = None,
) -> dict:
    """Обхожда gestapo.bg за дружествата на дадена дълбочина."""
    with session_scope() as db:
        project = _require_project(db, project_slug)
        params = {'depth': depth, 'force': force, 'limit': limit}
        try:
            with job_record(db, 'collect_gestapo', self.request.id, project, params) as job:
                pipeline = OPGPipeline(db, project)
                stats = pipeline.collect(
                    depth=depth,
                    force=force,
                    limit=limit,
                    progress=_progress_writer(db, job),
                )
                job.result = stats.as_dict()
                job.succeeded = stats.hits
                job.failed = stats.errors
                return job.result
        except RateLimitedError as exc:
            raise self.retry(
                exc=exc,
                countdown=exc.retry_after,
                max_retries=MAX_RATE_LIMIT_RETRIES,
            ) from exc


@celery_app.task(bind=True, name='opg.tasks.collect_gestapo_all')
def collect_gestapo_all_task(
    self: Task,
    project_slug: str,
    force: bool = False,
) -> dict:
    """Двата цикъла: справката, после вложените дружества.

    Цикъл 2 се пуска като отделна задача, за да може да бъде пренасрочен
    самостоятелно, ако източникът блокира точно в него.
    """
    first = collect_gestapo_task.apply_async(
        args=[project_slug], kwargs={'depth': 0, 'force': force}
    )
    second = collect_gestapo_task.apply_async(
        args=[project_slug],
        kwargs={'depth': 1, 'force': force},
        countdown=5,
    )
    return {'cycle1_task': first.id, 'cycle2_task': second.id}


@celery_app.task(bind=True, name='opg.tasks.collect_registry')
def collect_registry_task(
    self: Task,
    project_slug: str,
    force: bool = False,
    limit: int | None = None,
    collect_nested: bool = True,
) -> dict:
    """Взема данните за дружествата от справочното API.

    Пренасрочва се като обхожданията: източникът зад API-то също може да ни
    ограничи, а напредъкът е в базата.
    """
    with session_scope() as db:
        project = _require_project(db, project_slug)
        params = {'force': force, 'limit': limit, 'collect_nested': collect_nested}
        try:
            with job_record(db, 'collect_registry', self.request.id, project, params) as job:
                pipeline = OPGPipeline(db, project)
                stats = pipeline.collect_registry(
                    force=force,
                    limit=limit,
                    collect_nested=collect_nested,
                    progress=_progress_writer(db, job),
                )
                job.result = stats.as_dict()
                job.succeeded = stats.hits
                job.failed = stats.errors
                return job.result
        except RateLimitedError as exc:
            raise self.retry(
                exc=exc,
                countdown=exc.retry_after,
                max_retries=MAX_RATE_LIMIT_RETRIES,
            ) from exc


@celery_app.task(bind=True, name='opg.tasks.collect_sebra')
def collect_sebra_task(
    self: Task,
    project_slug: str,
    force: bool = False,
    limit: int | None = None,
) -> dict:
    """Проверява колко е платила държавата на дружествата (СЕБРА)."""
    with session_scope() as db:
        project = _require_project(db, project_slug)
        params = {'force': force, 'limit': limit}
        try:
            with job_record(db, 'collect_sebra', self.request.id, project, params) as job:
                pipeline = OPGPipeline(db, project)
                stats = pipeline.collect_sebra(
                    force=force,
                    limit=limit,
                    progress=_progress_writer(db, job),
                )
                job.result = stats.as_dict()
                job.succeeded = stats.hits
                return job.result
        except RateLimitedError as exc:
            raise self.retry(
                exc=exc,
                countdown=exc.retry_after,
                max_retries=MAX_RATE_LIMIT_RETRIES,
            ) from exc


@celery_app.task(bind=True, name='opg.tasks.collect_procurement')
def collect_procurement_task(
    self: Task,
    project_slug: str,
    force: bool = False,
    limit: int | None = None,
) -> dict:
    """Проверява дружествата за обществени поръчки (върви на браузърната опашка)."""
    with session_scope() as db:
        project = _require_project(db, project_slug)
        params = {'force': force, 'limit': limit}
        try:
            with job_record(db, 'collect_sigma', self.request.id, project, params) as job:
                pipeline = OPGPipeline(db, project)
                stats = pipeline.check_procurement(
                    force=force,
                    limit=limit,
                    progress=_progress_writer(db, job),
                )
                job.result = stats.as_dict()
                job.succeeded = stats.hits
                job.failed = stats.errors
                return job.result
        except RateLimitedError as exc:
            raise self.retry(
                exc=exc,
                countdown=exc.retry_after,
                max_retries=MAX_RATE_LIMIT_RETRIES,
            ) from exc


# ══════════════════════════════════════════════════════════════════════════════
# АНАЛИЗ И ИЗНОС
# ══════════════════════════════════════════════════════════════════════════════
@celery_app.task(bind=True, name='opg.tasks.build_network')
def build_network_task(
    self: Task,
    project_slug: str,
    min_firms: int | None = None,
    min_shared: int | None = None,
    nap_list_id: int | None = None,
    export: bool = True,
) -> dict:
    """Изгражда мрежата и по подразбиране изнася файловете веднага."""
    with session_scope() as db:
        project = _require_project(db, project_slug)
        params = {
            'min_firms': min_firms,
            'min_shared': min_shared,
            'nap_list_id': nap_list_id,
        }
        with job_record(db, 'build_network', self.request.id, project, params) as job:
            pipeline = OPGPipeline(db, project)
            result = pipeline.build_network(
                min_firms=min_firms,
                min_shared=min_shared,
                nap_list_id=nap_list_id,
            )
            payload: dict = {
                'run_id': result.run_id,
                'nodes': len(result.nodes),
                'edges': len(result.edges),
                'totals': result.totals,
            }
            if export and result.run_id is not None:
                payload['files'] = {
                    key: str(path)
                    for key, path in pipeline.export_all(result.run_id).items()
                }
            job.result = payload
            job.total = job.processed = job.succeeded = len(result.nodes)
            return payload


@celery_app.task(bind=True, name='opg.tasks.export_run')
def export_run_task(self: Task, project_slug: str, run_id: int | None = None) -> dict:
    """Изнася файловете за вече направен анализ."""
    with session_scope() as db:
        project = _require_project(db, project_slug)
        with job_record(db, 'export', self.request.id, project, {'run_id': run_id}) as job:
            pipeline = OPGPipeline(db, project)
            files = {key: str(path) for key, path in pipeline.export_all(run_id).items()}
            job.result = files
            return files


@celery_app.task(bind=True, name='opg.tasks.run_full_pipeline')
def run_full_pipeline_task(
    self: Task,
    project_slug: str,
    spravki: list[str] | None = None,
    nap_file: str | None = None,
    include_state_eiks: list[str] | None = None,
    skip_procurement: bool = False,
    min_firms: int | None = None,
    min_shared: int | None = None,
) -> dict:
    """Целият конвейер в една задача.

    Удобно за малки проучвания. При хиляди дружества пускай стъпките поотделно
    — така блокиране от източник пренасрочва само засегнатата стъпка, вместо
    да връща цялата верига в началото.
    """
    with session_scope() as db:
        project = _require_project(db, project_slug)
        params = {'spravki': spravki, 'nap_file': nap_file}
        try:
            with job_record(db, 'run_full', self.request.id, project, params) as job:
                pipeline = OPGPipeline(db, project)
                report = pipeline.run_full(
                    spravki=[Path(p) for p in spravki or []],
                    nap_file=Path(nap_file) if nap_file else None,
                    include_state_eiks=set(include_state_eiks or []),
                    skip_procurement=skip_procurement,
                    min_firms=min_firms,
                    min_shared=min_shared,
                )
                job.result = report
                return report
        except RateLimitedError as exc:
            raise self.retry(
                exc=exc,
                countdown=exc.retry_after,
                max_retries=MAX_RATE_LIMIT_RETRIES,
            ) from exc


@celery_app.task(name='opg.tasks.list_runs')
def list_runs_task(project_slug: str) -> list[dict]:
    """Анализите на едно проучване — за проверка отвън."""
    with session_scope() as db:
        project = _require_project(db, project_slug)
        return [
            {
                'run_id': run.id,
                'created_at': run.created_at.isoformat() if run.created_at else None,
                'min_firms': run.min_firms,
                'min_shared': run.min_shared,
                'nodes': run.node_count,
                'edges': run.edge_count,
            }
            for run in network_service.list_runs(db, project)
        ]
