"""Проучвания и дружествата в тях."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from opg.api.deps import get_db, get_project_or_404
from opg.api.schemas import (
    FirmOut,
    FirmPage,
    PipelineStatusOut,
    ProjectCreate,
    ProjectOut,
)
from opg.db.models import Firm, Project, ProjectFirm
from opg.services.pipeline import OPGPipeline
from opg.services.projects import create_project, list_projects

router = APIRouter(prefix='/projects', tags=['проучвания'])


@router.get('', response_model=list[ProjectOut], summary='Списък на проучванията')
def get_projects(db: Session = Depends(get_db)) -> list[Project]:
    return list_projects(db)


@router.post('', response_model=ProjectOut, status_code=201, summary='Ново проучване')
def post_project(payload: ProjectCreate, db: Session = Depends(get_db)) -> Project:
    """Създава проучване.

    Правилото за трите фирми: преди да се пуска каквото и да било, трябва да са
    установени поне три дружества, които обслужват интересите на лицето. Едно
    дружество дава случайна картина, две могат да се пресекат по съвпадение.
    Основанието за избора им се записва в scope_notes.
    """
    return create_project(
        db,
        name=payload.name,
        slug=payload.slug,
        description=payload.description,
        source_depth=payload.source_depth,
        scope_notes=payload.scope_notes,
    )


@router.get('/{slug}', response_model=ProjectOut, summary='Едно проучване')
def get_one(project: Project = Depends(get_project_or_404)) -> Project:
    return project


@router.get(
    '/{slug}/status',
    response_model=PipelineStatusOut,
    summary='Докъде е стигнало проучването',
)
def get_status(
    project: Project = Depends(get_project_or_404),
    db: Session = Depends(get_db),
) -> PipelineStatusOut:
    """Колко дружества има, колко предстои да бъдат проверени и къде е анализът."""
    status = OPGPipeline(db, project).status()
    return PipelineStatusOut(**status.as_dict())


@router.get('/{slug}/firms', response_model=FirmPage, summary='Дружествата в проучването')
def get_firms(
    project: Project = Depends(get_project_or_404),
    db: Session = Depends(get_db),
    depth: int | None = Query(None, ge=0, le=1, description='0 = справката, 1 = шапката'),
    pending_only: bool = Query(False, description='Само непроверените в gestapo'),
    limit: int = Query(100, ge=1, le=1000),
    offset: int = Query(0, ge=0),
) -> FirmPage:
    conditions = [ProjectFirm.project_id == project.id]
    if depth is not None:
        conditions.append(ProjectFirm.depth == depth)
    if pending_only:
        conditions.append(Firm.gestapo_checked_at.is_(None))

    base = select(Firm).join(ProjectFirm, ProjectFirm.firm_id == Firm.id).where(*conditions)
    total = db.scalar(
        select(func.count()).select_from(base.subquery())
    ) or 0
    items = list(db.scalars(base.order_by(Firm.name).limit(limit).offset(offset)))

    return FirmPage(
        total=total,
        limit=limit,
        offset=offset,
        items=[FirmOut.model_validate(firm) for firm in items],
    )
