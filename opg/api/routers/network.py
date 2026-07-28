"""Анализът: изграждане на мрежата, преглед и изтегляне на файловете."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from opg.api.deps import get_db, get_project_or_404
from opg.api.schemas import (
    EdgeOut,
    EdgePage,
    ExportFileOut,
    NetworkBuildRequest,
    NetworkRunOut,
    NodePage,
    NodeWithEgnOut,
    TaskAccepted,
)
from opg.db.models import NetworkEdge, NetworkNode, NetworkRun, Project
from opg.export import run_export_dir
from opg.services import network as network_service
from opg.tasks import pipeline_tasks

router = APIRouter(tags=['анализ'])

# Кое име на файл отговаря на кой вид износ.
EXPORT_FILES = {
    'nodes_csv': 'GEPHI_nodes.csv',
    'edges_csv': 'GEPHI_edges.csv',
    'totals_json': 'GEPHI_totals.json',
    'persons_xlsx': 'persons_report.xlsx',
    'firms_xlsx': 'opg.data.xlsx',
    'report_html': 'opg_report.html',
}


def _get_run(db: Session, project: Project, run_id: int) -> NetworkRun:
    run = db.get(NetworkRun, run_id)
    if run is None or run.project_id != project.id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f'Няма анализ #{run_id} в проучването {project.slug!r}',
        )
    return run


@router.post(
    '/projects/{slug}/network',
    response_model=TaskAccepted,
    status_code=202,
    summary='Изгражда мрежата',
)
def build_network(
    payload: NetworkBuildRequest,
    project: Project = Depends(get_project_or_404),
) -> TaskAccepted:
    """Изгражда мрежата с подадените прагове и записва анализа.

    Праговете се пазят до резултата. Всяка тяхна промяна променя картината и
    трябва да се посочва във всеки публикуван материал.
    """
    task = pipeline_tasks.build_network_task.delay(
        project.slug,
        payload.min_firms,
        payload.min_shared,
        payload.nap_list_id,
        payload.export,
    )
    return TaskAccepted(
        task_id=task.id,
        kind='build_network',
        message='Изграждането на мрежата е пуснато.',
    )


@router.get(
    '/projects/{slug}/runs',
    response_model=list[NetworkRunOut],
    summary='Анализите на проучването',
)
def list_runs(
    project: Project = Depends(get_project_or_404),
    db: Session = Depends(get_db),
) -> list[NetworkRun]:
    return network_service.list_runs(db, project)


@router.get(
    '/projects/{slug}/runs/{run_id}',
    response_model=NetworkRunOut,
    summary='Един анализ с обобщенията му',
)
def get_run(
    run_id: int,
    project: Project = Depends(get_project_or_404),
    db: Session = Depends(get_db),
) -> NetworkRun:
    """Полето totals съдържа сумите по УНИКАЛНА фирма.

    Сборът по участници брои една фирма толкова пъти, колкото участници от
    ядрото има в нея. В публикуван текст влизат числата от totals.
    """
    return _get_run(db, project, run_id)


@router.get(
    '/projects/{slug}/runs/{run_id}/nodes',
    response_model=NodePage,
    summary='Лицата в ядрото (СЪДЪРЖА ЕГН)',
)
def get_nodes(
    run_id: int,
    project: Project = Depends(get_project_or_404),
    db: Session = Depends(get_db),
    group: str | None = Query(None, description='Организатор / Ключов / Активен / Участник'),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> NodePage:
    run = _get_run(db, project, run_id)
    conditions = [NetworkNode.run_id == run.id]
    if group:
        conditions.append(NetworkNode.group == group)

    base = select(NetworkNode).where(*conditions)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    items = db.scalars(
        base.order_by(NetworkNode.firms_total.desc()).limit(limit).offset(offset)
    )
    return NodePage(
        total=total,
        limit=limit,
        offset=offset,
        items=[NodeWithEgnOut.model_validate(node) for node in items],
    )


@router.get(
    '/projects/{slug}/runs/{run_id}/edges',
    response_model=EdgePage,
    summary='Връзките между лицата',
)
def get_edges(
    run_id: int,
    project: Project = Depends(get_project_or_404),
    db: Session = Depends(get_db),
    edge_type: str | None = Query(None, description='Финансова / Смесена / Структурна'),
    min_weight: int | None = Query(None, ge=1),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> EdgePage:
    run = _get_run(db, project, run_id)
    conditions = [NetworkEdge.run_id == run.id]
    if edge_type:
        conditions.append(NetworkEdge.edge_type == edge_type)
    if min_weight is not None:
        conditions.append(NetworkEdge.weight >= min_weight)

    base = select(NetworkEdge).where(*conditions)
    total = db.scalar(select(func.count()).select_from(base.subquery())) or 0
    items = db.scalars(
        base.order_by(NetworkEdge.weight.desc(), NetworkEdge.nap_eur.desc())
        .limit(limit)
        .offset(offset)
    )
    return EdgePage(
        total=total,
        limit=limit,
        offset=offset,
        items=[EdgeOut.model_validate(edge) for edge in items],
    )


# ══════════════════════════════════════════════════════════════════════════════
# ФАЙЛОВЕ
# ══════════════════════════════════════════════════════════════════════════════
@router.post(
    '/projects/{slug}/runs/{run_id}/export',
    response_model=TaskAccepted,
    status_code=202,
    summary='Изнася файловете за анализа',
)
def export_run(
    run_id: int,
    project: Project = Depends(get_project_or_404),
) -> TaskAccepted:
    task = pipeline_tasks.export_run_task.delay(project.slug, run_id)
    return TaskAccepted(task_id=task.id, kind='export', message='Износът е пуснат.')


@router.get(
    '/projects/{slug}/runs/{run_id}/files',
    response_model=list[ExportFileOut],
    summary='Кои файлове са изнесени',
)
def list_files(
    run_id: int,
    project: Project = Depends(get_project_or_404),
    db: Session = Depends(get_db),
) -> list[ExportFileOut]:
    run = _get_run(db, project, run_id)
    directory = run_export_dir(project, run)

    files = []
    for kind, filename in EXPORT_FILES.items():
        path = directory / filename
        if path.exists():
            files.append(
                ExportFileOut(
                    kind=kind,
                    filename=filename,
                    size_bytes=path.stat().st_size,
                    url=f'/api/v1/projects/{project.slug}/runs/{run.id}/files/{kind}',
                )
            )
    return files


@router.get(
    '/projects/{slug}/runs/{run_id}/files/{kind}',
    summary='Изтегля изнесен файл (СЪДЪРЖА ЕГН)',
    response_class=FileResponse,
)
def download_file(
    run_id: int,
    kind: str,
    inline: bool = Query(
        False,
        description='Отваря файла в браузъра вместо да го сваля. Само за доклада.',
    ),
    project: Project = Depends(get_project_or_404),
    db: Session = Depends(get_db),
) -> FileResponse:
    """Изтегля един от изнесените файлове.

    Всички изнесени файлове съдържат ЕГН и не бива да напускат работната
    машина. Виж раздела за лични данни в README.
    """
    if kind not in EXPORT_FILES:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f'Непознат вид файл {kind!r}. Възможни: {sorted(EXPORT_FILES)}',
        )

    run = _get_run(db, project, run_id)
    path = run_export_dir(project, run) / EXPORT_FILES[kind]
    if not path.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f'{EXPORT_FILES[kind]} още не е изнесен — пусни POST .../export',
        )

    # inline се позволява само за доклада: той е наш HTML, генериран от базата.
    # За останалите видове оставяме сваляне, за да не се отваря чужд файл в
    # произхода на API-то.
    if inline and kind == 'report_html':
        return FileResponse(path, media_type='text/html')
    return FileResponse(path, filename=path.name)
