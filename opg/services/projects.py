"""Проучвания и дружества — създаване, свързване, търсене."""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from opg.config import settings
from opg.db.models import Firm, Project, ProjectFirm
from opg.logging_utils import get_logger
from opg.normalize import (
    clean_eik,
    clean_firm_name,
    is_institution,
    is_placeholder_name,
    is_state_eik,
    is_valid_eik,
)

log = get_logger(__name__)


class NestedFirm(Protocol):
    """Юридическо лице, вписано в дружество — общото между източниците.

    gestapo и справочното API описват вложената фирма с различни класове, но с
    едни и същи две полета. Протоколът е тук, за да не се прокрадне трети
    вариант на правилото за обхвата.
    """

    name: str
    firm_eik: str | None

_CYRILLIC_TO_LATIN = {
    'а': 'a', 'б': 'b', 'в': 'v', 'г': 'g', 'д': 'd', 'е': 'e', 'ж': 'zh',
    'з': 'z', 'и': 'i', 'й': 'y', 'к': 'k', 'л': 'l', 'м': 'm', 'н': 'n',
    'о': 'o', 'п': 'p', 'р': 'r', 'с': 's', 'т': 't', 'у': 'u', 'ф': 'f',
    'х': 'h', 'ц': 'ts', 'ч': 'ch', 'ш': 'sh', 'щ': 'sht', 'ъ': 'a',
    'ь': 'y', 'ю': 'yu', 'я': 'ya',
}


def slugify(text: str) -> str:
    """Превръща заглавие в машинно име, включително от кирилица."""
    lowered = unicodedata.normalize('NFKC', text).strip().lower()
    transliterated = ''.join(_CYRILLIC_TO_LATIN.get(c, c) for c in lowered)
    slug = re.sub(r'[^a-z0-9]+', '-', transliterated).strip('-')
    return slug[:80] or 'proekt'


def get_project(db: Session, slug: str) -> Project | None:
    """Проучване по машинно име."""
    return db.scalar(select(Project).where(Project.slug == slug))


def list_projects(db: Session) -> list[Project]:
    return list(db.scalars(select(Project).order_by(Project.created_at.desc())))


def create_project(
    db: Session,
    name: str,
    slug: str | None = None,
    description: str | None = None,
    source_depth: int | None = None,
    scope_notes: str | None = None,
) -> Project:
    """Създава проучване. Машинното име се извежда от заглавието, ако липсва."""
    base_slug = slug or slugify(name)
    candidate, counter = base_slug, 2
    while get_project(db, candidate) is not None:
        candidate = f'{base_slug}-{counter}'
        counter += 1

    project = Project(
        slug=candidate,
        name=name,
        description=description,
        source_depth=source_depth,
        scope_notes=scope_notes,
    )
    db.add(project)
    db.flush()
    log.info('Създадено проучване „%s" (%s)', project.name, project.slug)
    return project


def get_or_create_project(db: Session, slug: str, name: str | None = None) -> Project:
    """Намира проучването или го създава с подаденото заглавие."""
    project = get_project(db, slug)
    if project is not None:
        return project
    return create_project(db, name=name or slug, slug=slug)


# ══════════════════════════════════════════════════════════════════════════════
# ДРУЖЕСТВА
# ══════════════════════════════════════════════════════════════════════════════
def get_firm(db: Session, eik: str) -> Firm | None:
    return db.scalar(select(Firm).where(Firm.eik == clean_eik(eik)))


def upsert_firm(
    db: Session,
    eik: str,
    name: str = '',
    status: str = '',
) -> tuple[Firm, bool]:
    """Създава или допълва дружество по ЕИК. Връща (дружество, ново ли е).

    Наименованието се обновява само ако новото е по-пълно — източниците дават
    ту съкратен, ту пълен вариант, а по-дългият обикновено е верният. Статус,
    различен от „развиващ дейност", винаги побеждава: заличаването е по-ново
    състояние от неутралното.
    """
    eik = clean_eik(eik)
    if not is_valid_eik(eik):
        raise ValueError(f'Невалиден ЕИК: {eik!r}')

    name = clean_firm_name(name)[:512]
    firm = get_firm(db, eik)

    if firm is None:
        firm = Firm(
            eik=eik,
            name=name,
            status=status or '',
            is_institution=is_institution(name, eik),
        )
        db.add(firm)
        db.flush()
        return firm, True

    # Запушалка (ЕИК на мястото на наименованието) отстъпва на всяко истинско
    # име, независимо от дължината — иначе деветте цифри печелят завинаги.
    if name and (is_placeholder_name(firm.name, eik) or len(name) > len(firm.name or '')):
        firm.name = name
        firm.is_institution = is_institution(name, eik)
    # Заличаването е по-ново състояние от неутралното и го замества; неутрален
    # статус се записва само ако досега не сме имали никакъв.
    if status and (status != 'развиващ дейност' or not firm.status):
        firm.status = status

    return firm, False


def add_firm_to_project(
    db: Session,
    project: Project,
    firm: Firm,
    depth: int = 0,
    parent_eik: str | None = None,
) -> ProjectFirm:
    """Включва дружество в проучване (или връща вече съществуващата връзка)."""
    link = db.scalar(
        select(ProjectFirm).where(
            ProjectFirm.project_id == project.id,
            ProjectFirm.firm_id == firm.id,
        )
    )
    if link is not None:
        # Ако фирмата е дошла и от справката, и като вложена, по-малката
        # дълбочина е вярната — тя е в обхвата по същество.
        if depth < link.depth:
            link.depth = depth
            link.parent_eik = parent_eik
        return link

    link = ProjectFirm(
        project_id=project.id,
        firm_id=firm.id,
        depth=depth,
        parent_eik=parent_eik,
    )
    db.add(link)
    return link


def register_nested_firms(
    db: Session,
    project: Project,
    parent: Firm,
    nested: Sequence[NestedFirm],
) -> tuple[int, int]:
    """Добавя откритите вложени дружества за Цикъл 2. Връща (добавени, пропуснати).

    Филтрите пазят обхвата от разливане: публичните институции стават хъбове,
    които свързват всички с всички, а без таван едно дружество с двадесет
    юридически съдружника би удвоило работата само по себе си.

    Ползва се и от обхождането на gestapo, и от справочното API — правилото за
    обхвата е едно и не бива да се разминава между двата източника.
    """
    added = skipped = 0

    for entry in nested:
        if added >= settings.max_nested_per_firm:
            skipped += len(nested) - added
            log.debug(
                'Таван от %d вложени фирми за %s — пропуснати %d',
                settings.max_nested_per_firm, parent.eik, skipped,
            )
            break

        eik = entry.firm_eik or ''
        if not is_valid_eik(eik):
            skipped += 1
            continue
        if is_state_eik(eik) or is_institution(entry.name, eik):
            log.debug('Пропусната институция: %s (%s)', entry.name, eik)
            skipped += 1
            continue

        firm, _ = upsert_firm(db, eik, entry.name)
        link = db.scalar(
            select(ProjectFirm).where(
                ProjectFirm.project_id == project.id,
                ProjectFirm.firm_id == firm.id,
            )
        )
        if link is not None:
            skipped += 1
            continue

        add_firm_to_project(db, project, firm, depth=1, parent_eik=parent.eik)
        added += 1

    return added, skipped


def project_firms(db: Session, project: Project, depth: int | None = None) -> list[Firm]:
    """Дружествата в проучването, по избор само от определена дълбочина."""
    query = (
        select(Firm)
        .join(ProjectFirm, ProjectFirm.firm_id == Firm.id)
        .where(ProjectFirm.project_id == project.id)
    )
    if depth is not None:
        query = query.where(ProjectFirm.depth == depth)
    return list(db.scalars(query.order_by(Firm.name)))


def project_firm_count(db: Session, project: Project) -> int:
    return db.scalar(
        select(func.count(ProjectFirm.id)).where(ProjectFirm.project_id == project.id)
    ) or 0
