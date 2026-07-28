"""Уеб интерфейсът.

Една самостоятелна страница, която говори със същото API като настолния
клиент. Нищо не се тегли отвън — инструментът работи в затворена мрежа, а и
външните зависимости са лишна повърхност за атака при работа с лични данни.

Достъпен е на / и на /ui.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import HTMLResponse
from jinja2 import Environment, FileSystemLoader

from opg.config import settings

router = APIRouter(tags=['уеб интерфейс'], include_in_schema=False)

TEMPLATE_DIR = Path(__file__).resolve().parent.parent / 'templates'
TEMPLATE_NAME = 'ui.html.j2'


@lru_cache(maxsize=1)
def _render() -> str:
    """Изгражда страницата веднъж и я кешира.

    Единствената променлива е представката на API-то — самите данни се теглят
    от браузъра, а не се вграждат в шаблона.
    """
    environment = Environment(
        loader=FileSystemLoader(TEMPLATE_DIR),
        autoescape=True,
        keep_trailing_newline=True,
    )
    return environment.get_template(TEMPLATE_NAME).render(api_prefix=settings.api_prefix)


@router.get('/', response_class=HTMLResponse, summary='Уеб интерфейсът')
@router.get('/ui', response_class=HTMLResponse, summary='Уеб интерфейсът')
def web_ui() -> HTMLResponse:
    """Отдава страницата.

    ВНИМАНИЕ: интерфейсът показва и раздава ЕГН. Няма автентикация — държи се
    в затворена мрежа. Ако трябва да излезе навън, сложи истинско прокси пред
    него, а не полумярка тук.
    """
    return HTMLResponse(_render())
