"""FastAPI приложението.

Пуска се с:
    uvicorn opg.api.main:app --host 0.0.0.0 --port 8000

Документацията е на /docs, а схемата — на /openapi.json.

ВНИМАНИЕ ЗА ЛИЧНИТЕ ДАННИ: API-то раздава ЕГН на маршрутите за възли и за
изтегляне на файлове. То е предназначено за работа в затворена мрежа. Ако бъде
изложено навън, задължително сложи автентикация пред него — тук няма такава,
защото всяко половинчато решение би създало усещане за защита, каквато няма.
"""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from opg import __version__
from opg.api.routers import data, jobs, network, projects, ui
from opg.api.schemas import HealthOut
from opg.config import settings
from opg.db.base import get_engine, init_db
from opg.logging_utils import configure_logging, get_logger

log = get_logger(__name__)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Подготвя средата при старт."""
    configure_logging()
    settings.ensure_dirs()
    init_db()
    log.info('API-то е готово. База: %s', settings.database_url.split('@')[-1])
    yield
    get_engine().dispose()


app = FastAPI(
    title='Мрежов анализ на фирмени взаимосвързаности',
    version=__version__,
    description=(
        'Инструментът е механичен. Той не открива нищо сам — качеството на '
        'резултата се определя изцяло от качеството на входните данни.\n\n'
        'Съвместното участие в търговски дружества е формален факт от '
        'регистъра. То не установява вина, не доказва съгласувани действия и '
        'не описва естеството на отношенията между лицата.'
    ),
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=['*'],
    allow_headers=['*'],
)

app.include_router(projects.router, prefix=settings.api_prefix)
app.include_router(data.router, prefix=settings.api_prefix)
app.include_router(network.router, prefix=settings.api_prefix)
app.include_router(jobs.router, prefix=settings.api_prefix)
# Уеб интерфейсът стои в корена, без представка.
app.include_router(ui.router)


@app.get('/health', response_model=HealthOut, tags=['служебни'])
def health() -> HealthOut:
    """Проверка за живот — ползва се от Docker healthcheck."""
    database = 'ok'
    try:
        with get_engine().connect() as connection:
            connection.execute(text('SELECT 1'))
    except Exception as exc:  # pragma: no cover
        database = f'error: {exc}'

    broker = 'ok'
    try:
        from opg.tasks.celery_app import celery_app

        with celery_app.connection_or_acquire() as connection:
            connection.ensure_connection(max_retries=1, timeout=2)
    except Exception as exc:  # pragma: no cover
        broker = f'error: {exc}'

    return HealthOut(
        status='ok' if database == 'ok' and broker == 'ok' else 'degraded',
        version=__version__,
        database=database,
        broker=broker,
    )
