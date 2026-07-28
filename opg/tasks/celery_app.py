"""Настройка на Celery.

Задачите тук са дълги — обхождане на хиляди дружества с изчакване между
заявките. Затова настройките са за малко на брой тежки задачи, а не за много
леки: без предварително заделяне, с потвърждение след изпълнение и без
ограничение по време.
"""
from __future__ import annotations

from celery import Celery
from celery.schedules import crontab
from celery.signals import setup_logging, worker_process_init

from opg.config import settings
from opg.logging_utils import get_logger

log = get_logger(__name__)

# Опашки: браузърните задачи се въртят отделно, за да не заемат всички
# работници с чакане пред Selenium.
QUEUE_DEFAULT = 'opg'
QUEUE_BROWSER = 'opg-browser'


def sync_hours() -> list[int]:
    """Часовете от OPG_NAP_SYNC_HOURS, изчистени от невалидните стойности."""
    hours: list[int] = []
    for raw in settings.nap_sync_hours.split(','):
        value = raw.strip()
        if not value:
            continue
        try:
            hour = int(value)
        except ValueError:
            log.warning('Пропуснат невалиден час в OPG_NAP_SYNC_HOURS: %r', value)
            continue
        if 0 <= hour <= 23:
            hours.append(hour)
        else:
            log.warning('Часът %d е извън 0–23 и се пропуска.', hour)
    return sorted(set(hours))


def build_beat_schedule() -> dict[str, dict]:
    """Разписанието на повтарящите се задачи.

    Празно е, ако справочното API не е настроено — тогава списъкът на НАП се
    внася от файл на ръка и няма какво да се проверява. Така един и същ образ
    работи и с, и без API, без beat да се оплаква на празен ход.

    Проверката е няколко пъти на ден, защото публикуването не е в определен
    час. Тя е евтина: задачата първо пита само за датата и тегли стоте хиляди
    реда единствено когато публикацията наистина е нова.
    """
    if not settings.companyinfo_enabled:
        return {}

    hours = sync_hours()
    if not hours:
        log.warning('OPG_NAP_SYNC_HOURS е празен — списъкът на НАП няма да се проверява сам.')
        return {}

    return {
        'sync-nap': {
            'task': 'opg.tasks.sync_nap',
            'schedule': crontab(minute=settings.nap_sync_minute, hour=hours),
            'options': {'queue': QUEUE_DEFAULT},
        },
    }

celery_app = Celery('opg', broker=settings.broker_url, backend=settings.result_backend)

celery_app.conf.update(
    task_serializer='json',
    result_serializer='json',
    accept_content=['json'],
    timezone='Europe/Sofia',
    enable_utc=True,

    # Един работник взима една задача. Без това Celery заделя няколко напред и
    # при рестарт дълго обхождане се губи от опашката.
    worker_prefetch_multiplier=1,
    task_acks_late=True,
    task_reject_on_worker_lost=True,

    # Обхождането трае часове — не му слагаме таван, но пазим меко
    # предупреждение, за да се вижда, ако нещо е заседнало.
    task_soft_time_limit=None,
    task_time_limit=None,

    task_track_started=True,
    result_expires=60 * 60 * 24 * 7,

    task_default_queue=QUEUE_DEFAULT,
    task_routes={
        'opg.tasks.collect_procurement': {'queue': QUEUE_BROWSER},
    },

    beat_schedule=build_beat_schedule(),
)

celery_app.autodiscover_tasks(['opg.tasks'], related_name='pipeline_tasks', force=True)


@setup_logging.connect
def _configure_task_logging(**_kwargs: object) -> None:
    """Ползваме нашето логване вместо това на Celery."""
    from opg.logging_utils import configure_logging

    configure_logging()


@worker_process_init.connect
def _reset_db_connections(**_kwargs: object) -> None:
    """Всеки работен процес получава свой пул към базата.

    Без това forkнатите процеси споделят сокети, наследени от родителя, и
    Postgres връща „SSL error" или разкъсани отговори при паралелна работа.
    """
    from opg.db.base import get_engine

    get_engine().dispose(close=False)
