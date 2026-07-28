"""Износ на резултатите.

Базата е източникът на истината; тези файлове са производни от нея и се
правят при поискване. Всички съдържат ЕГН и не бива да напускат работната
машина — вж. раздела за лични данни в README.
"""
from __future__ import annotations

from pathlib import Path

from sqlalchemy.orm import Session

from opg.config import settings
from opg.db.models import NetworkRun, Project
from opg.export.excel import export_firms_workbook, export_persons_report
from opg.export.gephi import export_edges_csv, export_nodes_csv, export_totals_json
from opg.export.html_report import export_html_report
from opg.logging_utils import get_logger

log = get_logger(__name__)

__all__ = [
    'export_all',
    'export_edges_csv',
    'export_firms_workbook',
    'export_html_report',
    'export_nodes_csv',
    'export_persons_report',
    'export_totals_json',
    'run_export_dir',
]


def run_export_dir(project: Project, run: NetworkRun) -> Path:
    """Папка за файловете на конкретен анализ.

    Всеки анализ получава своя папка, за да не се презаписват резултатите от
    различни прагове един върху друг — точно тази подмяна прави публикуван
    материал незащитим.
    """
    directory = settings.export_dir / project.slug / f'run-{run.id:05d}'
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def export_all(db: Session, project: Project, run: NetworkRun) -> dict[str, Path]:
    """Изнася всички файлове за един анализ."""
    directory = run_export_dir(project, run)

    files = {
        'nodes_csv': export_nodes_csv(db, run, directory / 'GEPHI_nodes.csv'),
        'edges_csv': export_edges_csv(db, run, directory / 'GEPHI_edges.csv'),
        'totals_json': export_totals_json(run, directory / 'GEPHI_totals.json'),
        'persons_xlsx': export_persons_report(db, run, directory / 'persons_report.xlsx'),
        'firms_xlsx': export_firms_workbook(db, project, run, directory / 'opg.data.xlsx'),
        'report_html': export_html_report(db, project, run, directory / 'opg_report.html'),
    }

    log.info('Изнесени %d файла в %s', len(files), directory)
    return files
