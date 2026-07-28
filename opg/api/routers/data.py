"""Внасяне на данни и пускане на обхожданията."""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.orm import Session

from opg.api.deps import get_db, get_project_or_404, resolve_upload, save_upload
from opg.api.schemas import (
    CapabilitiesOut,
    CollectRequest,
    IngestPreviewOut,
    IngestRequest,
    NapListOut,
    NapSummaryOut,
    ProcurementRequest,
    RegistryRequest,
    StateTreeOut,
    TaskAccepted,
)
from opg.config import settings
from opg.db.models import Project
from opg.services import nap as nap_service
from opg.services.ingest import preview_file
from opg.sources.ciela import SUPPORTED_SUFFIXES
from opg.tasks import pipeline_tasks

router = APIRouter(tags=['данни'])


# ══════════════════════════════════════════════════════════════════════════════
# СПРАВКИ ЗА ВЗАИМОСВЪРЗАНОСТИ
# ══════════════════════════════════════════════════════════════════════════════
@router.post(
    '/uploads/spravka',
    response_model=IngestPreviewOut,
    summary='Качва справка и показва какво съдържа',
)
def upload_spravka(file: UploadFile = File(...)) -> IngestPreviewOut:
    """Качва .rtf/.txt/.docx и я разчита, БЕЗ да пипа базата.

    Отговорът изброява дружествата с ЕИК 000... (общини, министерства, партии,
    НПО). Те не влизат автоматично: една община свързва всички с всички и
    прави мрежата безсмислена. Кои от тях да влязат се посочва при внасянето.
    """
    path = save_upload(file, allowed_suffixes=set(SUPPORTED_SUFFIXES))
    parsed = preview_file(path)
    return IngestPreviewOut(
        upload_id=path.stem,
        filename=file.filename or path.name,
        firms=len(parsed.firms),
        persons=parsed.person_count,
        participations=parsed.participation_count,
        skipped_lines=parsed.skipped_lines,
        state_trees=[
            StateTreeOut(eik=tree.eik, name=tree.name, children=len(tree.children))
            for tree in parsed.state_trees.values()
        ],
    )


@router.post(
    '/projects/{slug}/ingest',
    response_model=TaskAccepted,
    status_code=202,
    summary='Внася качената справка в проучването',
)
def ingest(
    payload: IngestRequest,
    project: Project = Depends(get_project_or_404),
) -> TaskAccepted:
    path = resolve_upload(payload.upload_id)
    task = pipeline_tasks.ingest_file_task.delay(
        project.slug, str(path), payload.include_state_eiks
    )
    return TaskAccepted(
        task_id=task.id,
        kind='ingest',
        message=f'Внасянето на {path.name} е пуснато.',
    )


# ══════════════════════════════════════════════════════════════════════════════
# СПИСЪК НА НАП
# ══════════════════════════════════════════════════════════════════════════════
@router.get(
    '/capabilities',
    response_model=CapabilitiesOut,
    summary='Какво може тази инсталация',
    tags=['служебни'],
)
def capabilities() -> CapabilitiesOut:
    """Кои действия са налични — интерфейсите скриват останалите."""
    from opg.tasks.celery_app import sync_hours

    file_upload = nap_service.file_import_enabled()
    return CapabilitiesOut(
        companyinfo_enabled=settings.companyinfo_enabled,
        nap_file_upload_enabled=file_upload,
        nap_sync_enabled=not file_upload,
        nap_sync_hours=sync_hours() if settings.companyinfo_enabled else [],
        nap_upload_disabled_reason=(
            '' if file_upload else nap_service.FILE_IMPORT_DISABLED_MESSAGE
        ),
    )


@router.post(
    '/nap/lists',
    response_model=TaskAccepted,
    status_code=202,
    summary='Качва нова публикация на списъка на длъжниците',
)
def upload_nap(
    file: UploadFile = File(...),
    replace: bool = True,
    force: bool = False,
) -> TaskAccepted:
    """Внася dlazhnici.txt.

    Актуалността на този файл определя актуалността на целия анализ. Стар
    списък означава дълг, който може отдавна да е погасен.

    При настроено справочно API качването е изключено и връща 409: списъкът се
    взема оттам. force=true го позволява за архивна публикация — файлът се
    приема чак след проверката, за да не остава качен файл с ЕГН при отказ.
    """
    if not force and not nap_service.file_import_enabled():
        raise HTTPException(status_code=409, detail=nap_service.FILE_IMPORT_DISABLED_MESSAGE)

    path = save_upload(file, allowed_suffixes={'.txt'})
    task = pipeline_tasks.import_nap_task.delay(str(path), replace, force)
    return TaskAccepted(
        task_id=task.id,
        kind='import_nap',
        message=f'Внасянето на {file.filename} е пуснато.',
    )


@router.post(
    '/nap/sync',
    response_model=TaskAccepted,
    status_code=202,
    summary='Взема списъка на длъжниците през справочното API',
)
def sync_nap(force: bool = False) -> TaskAccepted:
    """Проверява за нова публикация и я внася, ако има такава.

    force=true тегли и когато датата не се е променила — за случая, в който
    има съмнение, че внесеното е повредено. Иначе непроменена публикация не се
    внася наново: това би откачило досегашните анализи от списъка, с който са
    направени (network_runs.nap_list_id е с ON DELETE SET NULL).
    """
    if nap_service.file_import_enabled():
        raise HTTPException(
            status_code=409,
            detail='Справочното API не е настроено — качи dlazhnici.txt.',
        )
    task = pipeline_tasks.sync_nap_task.delay(force)
    return TaskAccepted(
        task_id=task.id,
        kind='sync_nap',
        message='Проверката за нов списък на длъжниците е пусната.',
    )


@router.get('/nap/lists', response_model=list[NapListOut], summary='Публикациите на НАП')
def get_nap_lists(db: Session = Depends(get_db)) -> list:
    return nap_service.list_nap_lists(db)


@router.get(
    '/projects/{slug}/nap/summary',
    response_model=NapSummaryOut,
    summary='Колко от дружествата са длъжници',
)
def nap_summary(
    nap_list_id: int | None = None,
    project: Project = Depends(get_project_or_404),
    db: Session = Depends(get_db),
) -> NapSummaryOut:
    return NapSummaryOut(**nap_service.debtor_summary(db, project, nap_list_id))


# ══════════════════════════════════════════════════════════════════════════════
# ОБХОЖДАНИЯ
# ══════════════════════════════════════════════════════════════════════════════
@router.post(
    '/projects/{slug}/collect/gestapo',
    response_model=TaskAccepted,
    status_code=202,
    summary='Пуска обхождане на gestapo.bg',
)
def collect_gestapo(
    payload: CollectRequest,
    project: Project = Depends(get_project_or_404),
) -> TaskAccepted:
    """Обхожда дружествата на дадена дълбочина.

    Задачата е възобновима: вече проверените дружества се пропускат, а при
    блокиране от източника се пренасрочва автоматично.
    """
    task = pipeline_tasks.collect_gestapo_task.delay(
        project.slug, payload.depth, payload.force, payload.limit
    )
    return TaskAccepted(
        task_id=task.id,
        kind='collect_gestapo',
        message=f'Обхождането на ниво {payload.depth} е пуснато.',
    )


@router.post(
    '/projects/{slug}/collect/sigma',
    response_model=TaskAccepted,
    status_code=202,
    summary='Пуска проверка за обществени поръчки',
)
def collect_sigma(
    payload: ProcurementRequest,
    project: Project = Depends(get_project_or_404),
) -> TaskAccepted:
    task = pipeline_tasks.collect_procurement_task.delay(
        project.slug, payload.force, payload.limit
    )
    return TaskAccepted(
        task_id=task.id,
        kind='collect_sigma',
        message='Проверката за обществени поръчки е пусната.',
    )


def _require_companyinfo() -> None:
    """Отказва учтиво, ако справочното API не е настроено."""
    if not settings.companyinfo_enabled:
        raise HTTPException(
            status_code=409,
            detail='Справочното API не е настроено (OPG_COMPANYINFO_URL в .env).',
        )


@router.post(
    '/projects/{slug}/collect/registry',
    response_model=TaskAccepted,
    status_code=202,
    summary='Пуска взимане на данните от регистъра през справочното API',
)
def collect_registry(
    payload: RegistryRequest,
    project: Project = Depends(get_project_or_404),
) -> TaskAccepted:
    """Взема наименования, статуси, вписани лица и ЗДДС за дружествата.

    Работи на групи и е възобновима: вече проверените се пропускат.
    """
    _require_companyinfo()
    task = pipeline_tasks.collect_registry_task.delay(
        project.slug, payload.force, payload.limit, payload.collect_nested
    )
    return TaskAccepted(
        task_id=task.id,
        kind='collect_registry',
        message='Взимането на данните от регистъра е пуснато.',
    )


@router.post(
    '/projects/{slug}/collect/sebra',
    response_model=TaskAccepted,
    status_code=202,
    summary='Пуска проверка за плащания от държавния бюджет',
)
def collect_sebra(
    payload: ProcurementRequest,
    project: Project = Depends(get_project_or_404),
) -> TaskAccepted:
    _require_companyinfo()
    task = pipeline_tasks.collect_sebra_task.delay(
        project.slug, payload.force, payload.limit
    )
    return TaskAccepted(
        task_id=task.id,
        kind='collect_sebra',
        message='Проверката за плащания по СЕБРА е пусната.',
    )
