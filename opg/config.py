"""Конфигурация на приложението.

Всички настройки идват от променливи на средата (или от .env файл), за да
работи един и същ код еднакво на Windows, на Linux и в контейнер. Пътищата
се пазят като pathlib.Path и никъде не се пише буквален разделител — това
беше причината старите скриптове да тръгват само на машината на автора.

Префиксът на променливите е OPG_, например:

    OPG_DATA_DIR=/var/lib/opg
    OPG_DATABASE_URL=postgresql+psycopg://opg:opg@db:5432/opg
    OPG_MIN_FIRMS=2
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Пълната конфигурация на един процес (API, worker, CLI или GUI)."""

    model_config = SettingsConfigDict(
        env_file='.env',
        env_file_encoding='utf-8',
        env_prefix='OPG_',
        extra='ignore',
    )

    # ── Пътища ───────────────────────────────────────────────────────────────
    # data_dir е единственият задължителен път; останалите се извеждат от него.
    data_dir: Path = Field(default=Path('data'))

    # ── База данни ───────────────────────────────────────────────────────────
    database_url: str = 'postgresql+psycopg://opg:opg@localhost:5432/opg'
    db_echo: bool = False
    db_pool_size: int = 5

    # ── Celery / Redis ───────────────────────────────────────────────────────
    broker_url: str = 'redis://localhost:6379/0'
    result_backend: str = 'redis://localhost:6379/1'

    # ── Източници ────────────────────────────────────────────────────────────
    gestapo_base_url: str = 'https://gestapo.bg'
    sigma_base_url: str = 'https://sigma.midt.bg'

    # Изчакване между заявките. Източниците блокират при прекалено бърз обход.
    request_sleep: float = 2.0
    # Колко да чакаме при засечено блокиране и през колко да проверяваме.
    rate_limit_wait: int = 30 * 60
    rate_limit_check: int = 60
    max_retries: int = 5
    http_timeout: int = 20
    # Максимум вложени фирми, които се вземат от един запис в Цикъл 2.
    max_nested_per_firm: int = 8
    # Колко фирми да минат между два записа на напредъка в базата.
    checkpoint_every: int = 25

    user_agent: str = (
        'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36'
    )

    # ── Справочно API (собствен софтуер) ─────────────────────────────────────
    # Отделна наша инсталация с локално копие на публични регистри. Адресът и
    # ключът са ТАЙНИ: задават се единствено в .env и не влизат нито в кода,
    # нито в документацията, нито в изнесените файлове. Празен адрес изключва
    # адаптерите — конвейерът работи и без тях.
    companyinfo_url: str = ''
    companyinfo_token: SecretStr = SecretStr('')
    # Заявките са групови и опират до база, не до браузър — затова по-дълго
    # време за отговор от обичайното е нормално, не признак за проблем.
    companyinfo_timeout: int = 120
    # Колко дружества в една заявка. Таванът откъм API-то е 200.
    companyinfo_batch_size: int = 100
    # Кои източници зад API-то да се ползват. Само локалното копие на
    # регистъра: така не се харчат нито обхождания на чужди сайтове, нито
    # платени заявки. Празен списък значи „всички настроени".
    companyinfo_sources: list[str] = Field(default_factory=lambda: ['local'])
    # Изключено по подразбиране: API-то изнася сумите само на част от
    # финансиращите и ДФЗ и грантовете биха останали на нула. Виж
    # FUNDING_AMOUNT_FIELDS в opg/sources/companyinfo/registry.py.
    companyinfo_include_funding: bool = False
    companyinfo_include_sebra: bool = True
    # Справка по лице („в кои дружества участва") — по една заявка на лице.
    # Не разширява обхвата: само попълва броя участия до вписаното лице.
    companyinfo_person_graph: bool = False

    # ── Автоматична проверка за нов списък на НАП ────────────────────────────
    # Часове (по местно време), в които beat проверява за нова публикация.
    # Няколко пъти на ден, защото публикуването не е в определен час.
    # Проверката е евтина: тегли се само когато публикацията е нова.
    # Празна стойност изключва разписанието.
    nap_sync_hours: str = '2,8,14,20'
    nap_sync_minute: int = 15

    # ── Selenium ─────────────────────────────────────────────────────────────
    # Ако е зададен, ползваме отдалечен Chrome (услугата selenium в compose).
    # Ако е празен, вдигаме локален Chrome през webdriver-manager.
    selenium_remote_url: str | None = None
    selenium_page_timeout: int = 20

    # ── Прагове на анализа ───────────────────────────────────────────────────
    # Тези две числа определят кой влиза в мрежата и кои съвпадения се броят.
    # Всяка промяна променя картината и трябва да се посочва в публикациите.
    min_firms: int = 3
    min_shared: int = 2

    # Неотменимо фиксиран курс BGN→EUR (Регламент (ЕС) 2025/1409).
    # Ползва се само когато източникът не е дал сума в евро.
    bgn_eur_rate: float = 1.95583

    # Групи по брой участия — описателни, не оценъчни.
    group_organizer: int = 20
    group_key: int = 10
    group_active: int = 5

    # ── API / клиенти ────────────────────────────────────────────────────────
    api_url: str = 'http://localhost:8000'
    api_prefix: str = '/api/v1'
    cors_origins: list[str] = Field(default_factory=lambda: ['*'])
    log_level: str = 'INFO'

    # ── Изведени пътища ──────────────────────────────────────────────────────
    @computed_field  # type: ignore[prop-decorator]
    @property
    def upload_dir(self) -> Path:
        """Качените справки от правния софтуер (съдържат ЕГН)."""
        return self.data_dir / 'uploads'

    @computed_field  # type: ignore[prop-decorator]
    @property
    def export_dir(self) -> Path:
        """Генерираните Excel/CSV/HTML файлове (съдържат ЕГН)."""
        return self.data_dir / 'exports'

    @computed_field  # type: ignore[prop-decorator]
    @property
    def cache_dir(self) -> Path:
        """Кеш за неща като d3.min.js, за да не се тегли при всеки доклад."""
        return self.data_dir / 'cache'

    # ── Справочно API ────────────────────────────────────────────────────────
    # Нарочно НЕ са computed_field: изчислените полета влизат в model_dump() и
    # ключът би изтекъл при всяко изнасяне на настройките.
    @property
    def companyinfo_enabled(self) -> bool:
        """Настроено ли е справочното API."""
        return bool(self.companyinfo_url.strip())

    @property
    def companyinfo_token_value(self) -> str:
        """Ключът в чист вид — само за заглавката Authorization."""
        return self.companyinfo_token.get_secret_value()

    def ensure_dirs(self) -> None:
        """Създава работните папки. Извиква се веднъж при старт на процеса."""
        for path in (self.data_dir, self.upload_dir, self.export_dir, self.cache_dir):
            path.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Единствен екземпляр на настройките за целия процес."""
    return Settings()


settings = get_settings()
