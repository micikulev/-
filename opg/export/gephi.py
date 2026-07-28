"""Износ за Gephi — възли, ръбове и обобщения.

Заглавията на колоните са същите като в стария OPG_visualizer.py, за да
продължат да работят вече настроените проекти в Gephi.

Инструкция за Gephi:
    1. File → Import Spreadsheet → GEPHI_nodes.csv (Nodes table)
    2. File → Import Spreadsheet → GEPHI_edges.csv (Edges table, Undirected)
    3. Layout → ForceAtlas 2 → около 30 секунди
    4. Appearance → Node Size по „Firms_Total" (мин 5, макс 50)
    5. Appearance → Node Color по „Group"
    6. Appearance → Edge Color по „Тип_връзка"
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from opg.db.models import NetworkEdge, NetworkNode, NetworkRun
from opg.logging_utils import get_logger

log = get_logger(__name__)

# ВАЖНО: колоните се изброяват изрично, за да има заглавен ред и когато
# списъкът е празен. Празен CSV без колони чупи всичко надолу по веригата
# с неразбираемо „No columns to parse".
NODE_COLUMNS = [
    'Id', 'Label', 'Person_ID', 'EGN',
    'Firms_Total', 'Firms_Active', 'Firms_Inactive', 'Pct_Inactive',
    'NAP_Debt_LV', 'NAP_Debt_EUR', 'NAP_Firms',
    'Sigma_EUR', 'Sigma_Firms', 'EU_EUR', 'DFZ_EUR', 'Grant_EUR',
    'Roles', 'Group', 'Weight',
]

EDGE_COLUMNS = [
    'Source', 'Source_ID', 'Target', 'Target_ID', 'Weight',
    'Общи_фирми', 'Финансови_фирми', 'Структурни_фирми',
    'НАП_дълг_общи_лв', 'НАП_дълг_общи_€', 'Поръчки_общи_€',
    'Еврофондове_общи_€', 'Грантове_общи_€', 'Тип_връзка', 'Фирми_ЕИК',
]


def _nodes(db: Session, run: NetworkRun) -> list[NetworkNode]:
    return list(
        db.scalars(
            select(NetworkNode)
            .where(NetworkNode.run_id == run.id)
            .order_by(NetworkNode.firms_total.desc())
        )
    )


def _edges(db: Session, run: NetworkRun) -> list[NetworkEdge]:
    return list(
        db.scalars(
            select(NetworkEdge)
            .where(NetworkEdge.run_id == run.id)
            .order_by(NetworkEdge.weight.desc(), NetworkEdge.nap_eur.desc())
        )
    )


def node_to_row(node: NetworkNode) -> dict[str, object]:
    """Един възел във вида, който Gephi очаква."""
    return {
        'Id': node.person_key,
        'Label': node.label,
        'Person_ID': node.gestapo_id or '',
        'EGN': node.egn or '',
        'Firms_Total': node.firms_total,
        'Firms_Active': node.firms_active,
        'Firms_Inactive': node.firms_inactive,
        'Pct_Inactive': round(node.firms_inactive / max(node.firms_total, 1) * 100, 1),
        'NAP_Debt_LV': round(node.nap_bgn, 2),
        'NAP_Debt_EUR': round(node.nap_eur, 2),
        'NAP_Firms': node.nap_firms,
        'Sigma_EUR': round(node.sigma_eur, 2),
        'Sigma_Firms': node.sigma_firms,
        'EU_EUR': round(node.eu_eur, 2),
        'DFZ_EUR': round(node.dfz_eur, 2),
        'Grant_EUR': round(node.grant_eur, 2),
        'Roles': node.roles or '',
        'Group': node.group,
        'Weight': node.firms_total,
    }


def edge_to_row(edge: NetworkEdge) -> dict[str, object]:
    """Един ръб във вида, който Gephi очаква."""
    return {
        'Source': edge.source_label,
        'Source_ID': edge.source_key,
        'Target': edge.target_label,
        'Target_ID': edge.target_key,
        'Weight': edge.weight,
        'Общи_фирми': edge.shared_firms,
        'Финансови_фирми': edge.financial_firms,
        'Структурни_фирми': edge.structural_firms,
        'НАП_дълг_общи_лв': round(edge.nap_bgn, 2),
        'НАП_дълг_общи_€': round(edge.nap_eur, 2),
        'Поръчки_общи_€': round(edge.sigma_eur, 2),
        'Еврофондове_общи_€': round(edge.eu_eur, 2),
        'Грантове_общи_€': round(edge.grant_eur, 2),
        'Тип_връзка': edge.edge_type,
        'Фирми_ЕИК': '; '.join(edge.firm_eiks or []),
    }


def _write_csv(path: Path, columns: list[str], rows: list[dict[str, object]]) -> Path:
    """Записва CSV с BOM — Excel иначе показва кирилицата като йероглифи."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns)
        writer.writeheader()
        writer.writerows(rows)
    return path


def export_nodes_csv(db: Session, run: NetworkRun, path: Path) -> Path:
    rows = [node_to_row(node) for node in _nodes(db, run)]
    _write_csv(path, NODE_COLUMNS, rows)
    log.info('GEPHI_nodes.csv — %d възела', len(rows))
    return path


def export_edges_csv(db: Session, run: NetworkRun, path: Path) -> Path:
    rows = [edge_to_row(edge) for edge in _edges(db, run)]
    _write_csv(path, EDGE_COLUMNS, rows)
    log.info('GEPHI_edges.csv — %d ръба', len(rows))
    return path


def export_totals_json(run: NetworkRun, path: Path) -> Path:
    """Обобщенията по УНИКАЛНА фирма — числата за публикация.

    Сборът по участници брои една фирма толкова пъти, колкото участници от
    ядрото има в нея. В публикуван текст влизат тези тук.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(run.totals or {})
    payload.setdefault('run_id', run.id)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )
    log.info('GEPHI_totals.json — %d уникални фирми', payload.get('firms_unique', 0))
    return path
