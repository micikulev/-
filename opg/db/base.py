"""Двигател, сесии и създаване на схемата."""
from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

from sqlalchemy import create_engine, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from opg.config import settings
from opg.logging_utils import get_logger

log = get_logger(__name__)


class Base(DeclarativeBase):
    """Общ предшественик на всички модели."""


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    """Двигателят към Postgres. Един на процес.

    pool_pre_ping е задължителен: worker процесите стоят часове в изчакване
    при rate limit и в това време връзката се затваря отвън.
    """
    return create_engine(
        settings.database_url,
        echo=settings.db_echo,
        pool_size=settings.db_pool_size,
        max_overflow=10,
        pool_pre_ping=True,
        pool_recycle=1800,
        future=True,
    )


SessionLocal = sessionmaker(bind=None, autoflush=False, expire_on_commit=False)


def get_session() -> Session:
    """Нова сесия. Извикващият отговаря за затварянето ѝ."""
    return SessionLocal(bind=get_engine())


@contextmanager
def session_scope() -> Iterator[Session]:
    """Сесия с автоматичен commit/rollback.

        with session_scope() as db:
            db.add(...)
    """
    db = get_session()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def init_db() -> None:
    """Привежда схемата към последната ревизия.

    create_all() сам по себе си НЕ Е достатъчен: той създава липсващите
    таблици, но мълчаливо пропуска новите колони в заварена таблица. Така
    добавена колона изглежда налична в кода и липсва в базата, а инсталацията
    се чупи чак при първата заявка, която я иска.

    Затова двата пътя са разделени:

        празна база     create_all() създава всичко наведнъж → подпечатваме на
                        последната ревизия, миграциите нямат какво да добавят
        заварена база   пускаме миграциите — само те виждат разликите

    Миграциите са идемпотентни, така че и междинното състояние (база, вдигната
    с create_all() след добавянето на колоните, но без подпечатване) минава.
    """
    from opg.db import models  # noqa: F401  — регистрира моделите

    engine = get_engine()
    inspector = inspect(engine)
    # Празна ли е базата преди да я пипнем: firms е първата таблица от домейна.
    fresh = not inspector.has_table('firms')
    stamped = inspector.has_table('alembic_version')

    Base.metadata.create_all(bind=engine)

    if fresh and not stamped:
        _alembic('stamp')
        log.info('Създадена нова схема и подпечатана на последната ревизия.')
        return

    _alembic('upgrade')
    log.info('Схемата в базата е проверена и допълнена.')


def _migrations_path() -> Path | None:
    """Папката с миграциите до пакета, ако е налична.

    В контейнера тя се копира до opg/; при пускане от хранилището е до него.
    Липсата ѝ не е фатална — само значи, че разликите по схемата няма кой да
    приложи, и това трябва да се види в дневника.
    """
    directory = Path(__file__).resolve().parents[2] / 'migrations'
    return directory if (directory / 'env.py').exists() else None


def _alembic(action: str) -> None:
    """Пуска `alembic upgrade head` или `alembic stamp head` в процеса.

    Извиква се само от init_db(), тоест само от процеса, който вдига API-то —
    работниците не мигрират и не се състезават за схемата.
    """
    directory = _migrations_path()
    if directory is None:
        log.warning(
            'Папката с миграциите липсва — новите колони по схемата няма да '
            'бъдат добавени. Пусни „alembic upgrade head" на ръка.'
        )
        return

    try:
        from alembic import command
        from alembic.config import Config
    except ImportError:  # pragma: no cover — alembic е в requirements.txt
        log.warning('Alembic не е инсталиран — схемата остава непроменена.')
        return

    config = Config()
    config.set_main_option('script_location', str(directory))
    config.set_main_option('sqlalchemy.url', settings.database_url)

    if action == 'stamp':
        command.stamp(config, 'head')
    else:
        command.upgrade(config, 'head')
