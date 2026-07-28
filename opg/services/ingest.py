"""Внасяне на справки от правния софтуер в базата.

Заменя import_data.py + разчитането на data.txt в началото на opg.py.
Дедупликацията, която старият скрипт правеше на ръка по ЕИК и ЕГН, тук е
свойство на схемата: ЕИК и ЕГН са уникални колони.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy.orm import Session

from opg.db.models import Project
from opg.logging_utils import get_logger
from opg.services.persons import PersonResolver
from opg.services.projects import add_firm_to_project, upsert_firm
from opg.sources import ciela
from opg.sources.ciela import ParseResult

log = get_logger(__name__)


@dataclass(slots=True)
class IngestStats:
    """Какво е влязло при едно внасяне."""

    firms_seen: int = 0
    firms_new: int = 0
    persons_seen: int = 0
    persons_new: int = 0
    participations_new: int = 0
    state_firms_included: int = 0
    state_firms_skipped: int = 0
    skipped_lines: int = 0
    state_trees: list[dict[str, object]] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            'firms_seen': self.firms_seen,
            'firms_new': self.firms_new,
            'persons_seen': self.persons_seen,
            'persons_new': self.persons_new,
            'participations_new': self.participations_new,
            'state_firms_included': self.state_firms_included,
            'state_firms_skipped': self.state_firms_skipped,
            'skipped_lines': self.skipped_lines,
        }


def preview_file(path: Path) -> ParseResult:
    """Разчита файла, без да пипа базата.

    Ползва се от GUI-то и от API-то, за да покажат 000-дружествата и да питат
    потребителя кои от тях да влязат в анализа.
    """
    return ciela.parse_file(path)


def ingest_parse_result(
    db: Session,
    project: Project,
    parsed: ParseResult,
    include_state_eiks: set[str] | None = None,
) -> IngestStats:
    """Записва разчетената справка в базата и я връзва към проучването.

    include_state_eiks изброява кои дружества с ЕИК 000... да бъдат включени.
    По подразбиране не влиза нито едно: една община свързва всички с всички и
    прави мрежата безсмислена.
    """
    include_state_eiks = include_state_eiks or set()
    stats = IngestStats(skipped_lines=parsed.skipped_lines)
    resolver = PersonResolver(db)

    # ── Обикновени дружества ─────────────────────────────────────────────────
    for parsed_firm in parsed.firms.values():
        stats.firms_seen += 1
        firm, created = upsert_firm(
            db, parsed_firm.eik, parsed_firm.name, parsed_firm.status
        )
        stats.firms_new += int(created)
        add_firm_to_project(db, project, firm, depth=0)

        for parsed_person in parsed_firm.people.values():
            person = resolver.resolve(name=parsed_person.name, egn=parsed_person.egn)
            resolver.link(firm.id, person, source='ciela')
            stats.participations_new += 1

    # ── Дружества с ЕИК 000... ───────────────────────────────────────────────
    for tree in parsed.state_trees.values():
        entry = {'eik': tree.eik, 'name': tree.name, 'children': len(tree.children)}
        stats.state_trees.append(entry)
        if tree.eik in include_state_eiks:
            firm, _ = upsert_firm(db, tree.eik, tree.name)
            add_firm_to_project(db, project, firm, depth=0)
            stats.state_firms_included += 1
        else:
            stats.state_firms_skipped += 1

    # ── Лица без дружество ───────────────────────────────────────────────────
    # Появяват се, когато справката изброява лицето, без да е ясно под кое
    # дружество стои. Записваме ги, защото носят ЕГН за моста към gestapo.
    for parsed_person in parsed.persons.values():
        resolver.resolve(name=parsed_person.name, egn=parsed_person.egn)

    db.flush()
    stats.persons_seen = len(parsed.persons)
    stats.persons_new = resolver.stats.created
    resolver.log_stats()

    log.info(
        'Внесени: %d дружества (%d нови), %d лица (%d нови), %d участия. '
        '000-дружества: %d включени / %d пропуснати',
        stats.firms_seen, stats.firms_new,
        stats.persons_seen, stats.persons_new,
        stats.participations_new,
        stats.state_firms_included, stats.state_firms_skipped,
    )
    return stats


def ingest_file(
    db: Session,
    project: Project,
    path: Path,
    include_state_eiks: set[str] | None = None,
) -> IngestStats:
    """Разчита файл и го внася в проучването."""
    parsed = ciela.parse_file(path)
    return ingest_parse_result(db, project, parsed, include_state_eiks)


def ingest_legacy_data_txt(
    db: Session,
    project: Project,
    path: Path,
) -> IngestStats:
    """Внася стар data.txt — за пренасяне на вече събрани проучвания."""
    parsed = ciela.parse_data_txt(path)
    return ingest_parse_result(db, project, parsed, include_state_eiks=set())
