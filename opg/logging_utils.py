"""Логване с цветове, съвместимо с навика от старите скриптове.

Старите скриптове предефинираха ANSI константите и функцията log() във всеки
файл и пишеха в свой .log. Тук е едно място, върху стандартния logging, за да
работи еднакво в терминал, в контейнер и под Celery.

Цветовете се изключват автоматично, когато изходът не е терминал (пренасочен
лог, docker logs, CI), както и при зададена NO_COLOR.
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import ClassVar

from opg.config import settings

# ── ANSI кодове ──────────────────────────────────────────────────────────────
RESET = '\033[0m'
BOLD = '\033[1m'
RED = '\033[91m'
GREEN = '\033[92m'
YELLOW = '\033[93m'
BLUE = '\033[94m'
MAGENTA = '\033[95m'
CYAN = '\033[96m'
GREY = '\033[90m'


def _colors_enabled() -> bool:
    if os.environ.get('NO_COLOR'):
        return False
    if os.environ.get('FORCE_COLOR'):
        return True
    return sys.stderr.isatty()


COLORS_ON = _colors_enabled()


def paint(text: str, color: str) -> str:
    """Оцветява текста само ако изходът го поддържа."""
    return f'{color}{text}{RESET}' if COLORS_ON and color else text


class _ColorFormatter(logging.Formatter):
    """Оцветява нивото, а не цялото съобщение — така остава четимо в файл."""

    LEVEL_COLORS: ClassVar[dict[int, str]] = {
        logging.DEBUG: GREY,
        logging.INFO: RESET,
        logging.WARNING: YELLOW,
        logging.ERROR: RED,
        logging.CRITICAL: RED + BOLD,
    }

    def format(self, record: logging.LogRecord) -> str:
        ts = self.formatTime(record, '%H:%M:%S')
        color = self.LEVEL_COLORS.get(record.levelno, RESET)
        msg = record.getMessage()
        if record.exc_info:
            msg = f'{msg}\n{self.formatException(record.exc_info)}'
        return f'{paint(f"[{ts}]", GREY)} {paint(msg, color)}'


_configured = False


def configure_logging(log_file: Path | None = None) -> None:
    """Настройва кореновия logger. Извиква се веднъж при старт на процеса."""
    global _configured
    if _configured:
        return

    root = logging.getLogger()
    root.setLevel(settings.log_level.upper())

    stream = logging.StreamHandler(sys.stderr)
    stream.setFormatter(_ColorFormatter())
    root.addHandler(stream)

    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        file_handler = logging.FileHandler(log_file, encoding='utf-8')
        file_handler.setFormatter(
            logging.Formatter('[%(asctime)s] %(levelname)-7s %(name)s: %(message)s')
        )
        root.addHandler(file_handler)

    # Библиотеките бърборят твърде много на ниво INFO. alembic е тук, защото
    # init_db() го пуска при всеки старт и десетина реда за заредени приставки
    # изтласкват от екрана единствения важен ред — какво е променил по схемата.
    for noisy in ('urllib3', 'selenium', 'WDM', 'httpx', 'httpcore', 'alembic'):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    _configured = True


def get_logger(name: str) -> logging.Logger:
    """Logger за модул. Ползвай get_logger(__name__)."""
    return logging.getLogger(name)


def section(logger: logging.Logger, title: str) -> None:
    """Заглавна лента — както в старите скриптове, за разпознаваем изход."""
    line = '═' * 65
    logger.info(paint(line, CYAN))
    logger.info(paint(f'  {title}', CYAN + BOLD))
    logger.info(paint(line, CYAN))
