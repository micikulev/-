"""Четимият HTML доклад.

Един самостоятелен файл с интерактивна мрежа, обобщени данни и подредени
таблици. Отваря се в браузър, не изисква сървър, а при Ctrl+P → Save as PDF се
форматира за A4.

ТОЗИ ДОКЛАД Е РАБОТЕН ИНСТРУМЕНТ, НЕ МАТЕРИАЛ ЗА ПУБЛИКУВАНЕ. Показва ЕГН, за
да може анализаторът да различава лицата.

Шаблонът е templates/report.html.j2 — извлечен дословно от стария report.py.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select
from sqlalchemy.orm import Session

from opg.config import settings
from opg.db.models import NetworkEdge, NetworkNode, NetworkRun, Project
from opg.logging_utils import get_logger

log = get_logger(__name__)

TEMPLATE_DIR = Path(__file__).parent / 'templates'
TEMPLATE_NAME = 'report.html.j2'

D3_URL = 'https://cdnjs.cloudflare.com/ajax/libs/d3/7.9.0/d3.min.js'
D3_MIN_BYTES = 50_000  # по-малък файл значи грешка от CDN, не библиотека


def _environment() -> Environment:
    """Jinja среда за шаблона.

    Автоматичното екраниране е изключено: шаблонът е наш и подава готов HTML
    (етикета на D3) и JSON. Данните минават през json.dumps, а не през
    шаблонни изрази.
    """
    return Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        autoescape=select_autoescape(enabled_extensions=(), default=False),
        keep_trailing_newline=True,
    )


def load_d3() -> str:
    """Връща <script> етикет с D3 — от кеша, от мрежата или като външна връзка.

    Вграждането прави доклада наистина самостоятелен: отваря се и на машина
    без интернет, което при работа с чувствителни данни е за предпочитане.
    """
    cache_path = settings.cache_dir / 'd3.min.js'

    if cache_path.exists():
        source = cache_path.read_text(encoding='utf-8')
        if len(source) > D3_MIN_BYTES:
            log.info('D3.js от кеша (%d KB)', len(source) // 1024)
            return f'<script>{source}</script>'
        log.warning('Кешираният D3.js е невалиден (%d байта) — свалям наново', len(source))

    try:
        request = urllib.request.Request(D3_URL, headers={'User-Agent': settings.user_agent})
        with urllib.request.urlopen(request, timeout=30) as response:
            source = response.read().decode('utf-8')
        if len(source) <= D3_MIN_BYTES:
            raise ValueError(f'Файлът е твърде малък ({len(source)} байта)')
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(source, encoding='utf-8')
        log.info('D3.js свален и кеширан (%d KB)', len(source) // 1024)
        return f'<script>{source}</script>'
    except (urllib.error.URLError, ValueError, OSError) as exc:
        log.warning('D3.js не можа да се свали (%s) — докладът ще иска интернет', exc)
        return f'<script src="{D3_URL}"></script>'


def node_payload(node: NetworkNode) -> dict[str, object]:
    """Един възел във вида, който скриптът в доклада очаква."""
    return {
        'id': node.person_key,
        'label': node.label,
        'group': node.group,
        'firms': node.firms_total,
        'firms_active': node.firms_active,
        'firms_inactive': node.firms_inactive,
        'nap': round(node.nap_eur, 2),
        'nap_firms': node.nap_firms,
        'sigma': round(node.sigma_eur, 2),
        'sigma_firms': node.sigma_firms,
        'eu': round(node.eu_eur, 2),
        'dfz': round(node.dfz_eur, 2),
        'grant': round(node.grant_eur, 2),
        'roles': node.roles or '',
        'weight': node.firms_total,
    }


def edge_payload(edge: NetworkEdge) -> dict[str, object]:
    """Един ръб във вида, който скриптът в доклада очаква."""
    return {
        'source': edge.source_key,
        'target': edge.target_key,
        'source_label': edge.source_label,
        'target_label': edge.target_label,
        'weight': edge.weight,
        'type': edge.edge_type,
        'nap': round(edge.nap_eur, 2),
        'sigma': round(edge.sigma_eur, 2),
        'eu': round(edge.eu_eur, 2),
        'grant': round(edge.grant_eur, 2),
        'fin_firms': edge.financial_firms,
        'str_firms': edge.structural_firms,
    }


def build_payload(db: Session, run: NetworkRun) -> dict[str, object]:
    """Целият набор данни за доклада."""
    nodes = db.scalars(
        select(NetworkNode)
        .where(NetworkNode.run_id == run.id)
        .order_by(NetworkNode.firms_total.desc())
    )
    edges = db.scalars(
        select(NetworkEdge)
        .where(NetworkEdge.run_id == run.id)
        .order_by(NetworkEdge.weight.desc())
    )
    return {
        'nodes': [node_payload(n) for n in nodes],
        'edges': [edge_payload(e) for e in edges],
        'totals': dict(run.totals or {}),
    }


def export_html_report(
    db: Session,
    project: Project,
    run: NetworkRun,
    path: Path,
) -> Path:
    """Генерира самостоятелния HTML доклад."""
    payload = build_payload(db, run)

    # „</" се екранира, за да не затвори <script> блока, ако попадне в име.
    data_json = json.dumps(payload, ensure_ascii=False).replace('</', r'<\/')

    template = _environment().get_template(TEMPLATE_NAME)
    html = template.render(
        d3_tag=load_d3(),
        data_json=data_json,
        node_count=len(payload['nodes']),  # type: ignore[arg-type]
        report_date=datetime.now().strftime('%d.%m.%Y %H:%M'),
    )

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(html, encoding='utf-8')
    log.info(
        'opg_report.html — %d възела, %d връзки, %d KB',
        len(payload['nodes']), len(payload['edges']), len(html) // 1024,  # type: ignore[arg-type]
    )
    return path
