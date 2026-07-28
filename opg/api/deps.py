"""Общи зависимости за маршрутите."""
from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path

from fastapi import Depends, HTTPException, UploadFile, status
from fastapi import Path as PathParam
from sqlalchemy.orm import Session

from opg.config import settings
from opg.db.base import get_session
from opg.db.models import Project
from opg.services.projects import get_project

# Максимален размер на качен файл. Списъкът на НАП е около 30 MB.
MAX_UPLOAD_BYTES = 128 * 1024 * 1024
UPLOAD_CHUNK = 1024 * 1024


def get_db() -> Iterator[Session]:
    """Сесия за един HTTP request."""
    db = get_session()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def get_project_or_404(
    slug: str = PathParam(..., description='Машинното име на проучването'),
    db: Session = Depends(get_db),
) -> Project:
    project = get_project(db, slug)
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f'Няма проучване с машинно име {slug!r}',
        )
    return project


def save_upload(upload: UploadFile, allowed_suffixes: set[str] | None = None) -> Path:
    """Записва качен файл в папката за качвания и връща пътя.

    Името се заменя с идентификатор, за да не може качващият да пише извън
    папката чрез „../" в името на файла.
    """
    original = Path(upload.filename or 'upload')
    suffix = original.suffix.lower()

    if allowed_suffixes and suffix not in allowed_suffixes:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f'Неподдържан формат {suffix!r}. Очаквани: {sorted(allowed_suffixes)}',
        )

    settings.upload_dir.mkdir(parents=True, exist_ok=True)
    target = settings.upload_dir / f'{uuid.uuid4().hex}{suffix}'

    written = 0
    with target.open('wb') as handle:
        while chunk := upload.file.read(UPLOAD_CHUNK):
            written += len(chunk)
            if written > MAX_UPLOAD_BYTES:
                handle.close()
                target.unlink(missing_ok=True)
                raise HTTPException(
                    status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                    detail=f'Файлът надхвърля {MAX_UPLOAD_BYTES // 1024 // 1024} MB',
                )
            handle.write(chunk)

    return target


def resolve_upload(upload_id: str) -> Path:
    """Намира вече качен файл по идентификатора му.

    Идентификаторът се проверява, че е шестнадесетичен и че полученият път
    наистина е в папката за качвания — иначе „../" би прочел произволен файл.
    """
    stem = Path(upload_id).name
    matches = [p for p in settings.upload_dir.glob(f'{stem}*') if p.is_file()]
    if not matches:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f'Няма качен файл с идентификатор {upload_id!r}',
        )
    resolved = matches[0].resolve()
    if not resolved.is_relative_to(settings.upload_dir.resolve()):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail='Невалиден път')
    return resolved
