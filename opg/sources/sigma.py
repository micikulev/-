"""Обществени поръчки от sigma.midt.bg.

Източникът блокира обикновените HTTP заявки и рендира съдържанието с
JavaScript, затова тук се кара браузър.

В контейнер не инсталираме Chrome в образа — вдига се отделна услуга
`selenium` и се свързваме към нея по мрежата (OPG_SELENIUM_REMOTE_URL).
Без зададен адрес пада на локален Chrome през webdriver-manager, за да работи
и при пускане от машината на разработчика.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass

from bs4 import BeautifulSoup
from selenium import webdriver
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support import expected_conditions as EC
from selenium.webdriver.support.ui import WebDriverWait

from opg.config import settings
from opg.logging_utils import get_logger
from opg.normalize import parse_sigma_amount
from opg.sources.errors import RateLimitedError, SourceError

log = get_logger(__name__)


@dataclass(slots=True)
class ProcurementSnapshot:
    """Обобщение на обществените поръчки за едно дружество."""

    result: str  # hit | miss | error
    total_eur: float | None = None
    contracts: int | None = None
    institutions: int | None = None
    sector: str = ''
    period: str = ''
    url: str = ''
    error: str | None = None


_RATE_LIMIT_MARKERS = (
    'too many requests',
    'temporarily blocked',
    'rate limit',
    'access denied',
    'forbidden',
)

# Дружество, с което проверяваме дали блокирането е вдигнато.
_PROBE_EIK = '131279951'
_PROBE_MARKER = 'РОШ'


def is_rate_limited(text: str) -> bool:
    head = text[:3000].lower()
    return any(marker in head for marker in _RATE_LIMIT_MARKERS)


def build_options() -> Options:
    """Опции за headless Chrome, еднакви за локален и отдалечен драйвер."""
    options = Options()
    options.add_argument('--headless=new')
    options.add_argument('--no-sandbox')
    options.add_argument('--disable-dev-shm-usage')
    options.add_argument('--disable-gpu')
    options.add_argument('--window-size=1920,1080')
    options.add_argument('--lang=bg-BG')
    options.add_argument('--log-level=3')
    options.add_argument('--disable-blink-features=AutomationControlled')
    options.set_capability('goog:loggingPrefs', {'browser': 'OFF'})
    # Изображенията не носят информация тук и само бавят зареждането.
    options.add_experimental_option('prefs', {
        'intl.accept_languages': 'bg,bg-BG',
        'profile.default_content_setting_values.images': 2,
    })
    return options


class SigmaClient:
    """Браузърен клиент към sigma.midt.bg.

    Ползва се като контекстен мениджър — браузърът трябва да се затвори
    задължително, иначе процесите се трупат:

        with SigmaClient() as client:
            snapshot = client.fetch('131086308')
    """

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = (base_url or settings.sigma_base_url).rstrip('/')
        self._driver: webdriver.Remote | webdriver.Chrome | None = None

    def __enter__(self) -> SigmaClient:
        self.start()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.quit()

    # ── Жизнен цикъл на браузъра ─────────────────────────────────────────────
    def start(self) -> None:
        if self._driver is not None:
            return
        options = build_options()
        if settings.selenium_remote_url:
            log.info('Свързване към отдалечен Selenium: %s', settings.selenium_remote_url)
            self._driver = webdriver.Remote(
                command_executor=settings.selenium_remote_url,
                options=options,
            )
        else:
            log.info('Стартиране на локален Chrome през webdriver-manager')
            from selenium.webdriver.chrome.service import Service
            from webdriver_manager.chrome import ChromeDriverManager

            self._driver = webdriver.Chrome(
                service=Service(ChromeDriverManager().install()),
                options=options,
            )
        self._driver.set_page_load_timeout(settings.selenium_page_timeout)

    def quit(self) -> None:
        if self._driver is None:
            return
        try:
            self._driver.quit()
        except Exception as exc:  # pragma: no cover — затварянето не бива да чупи задачата
            log.warning('Грешка при затваряне на браузъра: %s', exc)
        finally:
            self._driver = None

    @property
    def driver(self) -> webdriver.Remote | webdriver.Chrome:
        if self._driver is None:
            raise SourceError('Браузърът не е стартиран — ползвай SigmaClient като context manager')
        return self._driver

    # ── Зареждане ────────────────────────────────────────────────────────────
    def _load(self, url: str) -> str:
        """Зарежда страница и връща текста ѝ."""
        self.driver.get(url)
        WebDriverWait(self.driver, settings.selenium_page_timeout).until(
            EC.presence_of_element_located((By.TAG_NAME, 'body'))
        )
        time.sleep(1.5)  # изчакваме JS рендирането
        return BeautifulSoup(self.driver.page_source, 'html.parser').get_text(separator='\n')

    def probe(self) -> bool:
        """Проверява дали достъпът е възстановен след блокиране."""
        try:
            text = self._load(f'{self.base_url}/companies/{_PROBE_EIK}')
        except Exception:
            return False
        return not is_rate_limited(text) and _PROBE_MARKER in text

    def fetch(self, eik: str) -> ProcurementSnapshot:
        """Проверява едно дружество за спечелени обществени поръчки."""
        url = f'{self.base_url}/companies/{eik}'
        try:
            body_text = self._load(url)
        except Exception as exc:
            return ProcurementSnapshot(result='error', error=str(exc), url=url)

        if is_rate_limited(body_text):
            raise RateLimitedError(
                'sigma.midt.bg е ограничил достъпа',
                retry_after=settings.rate_limit_wait,
            )

        current_url = (self.driver.current_url or '').rstrip('/')
        if (
            'Нищо не намерихме' in body_text
            or 'няма данни' in body_text.lower()
            or current_url == f'{self.base_url}/companies'
            or eik not in body_text
        ):
            return ProcurementSnapshot(
                result='miss',
                url=f'{self.base_url}/search?q={eik}',
            )

        return _parse_company_page(body_text, url)


# ══════════════════════════════════════════════════════════════════════════════
# РАЗЧИТАНЕ
# ══════════════════════════════════════════════════════════════════════════════
_PERIOD_RE = re.compile(r'[а-я]+ \d{4}\s*[—–-]\s*[а-я]+ \d{4}', re.IGNORECASE)
_CPV_RE = re.compile(r'\s*\(CPV[^)]*\).*$')
_PERCENT_TAIL_RE = re.compile(r'\s*\d+%.*$')


def _parse_company_page(body_text: str, url: str) -> ProcurementSnapshot:
    """Разчита текста на страницата.

    Страницата е таблица от етикет и стойност на съседни редове, затова
    търсим етикета и вземаме следващия ред.
    """
    lines = [line.strip() for line in body_text.split('\n') if line.strip()]

    def value_after(label: str) -> str | None:
        lowered = label.lower()
        for index, line in enumerate(lines):  # първо точно съвпадение
            if line.lower() == lowered and index + 1 < len(lines):
                return lines[index + 1]
        for index, line in enumerate(lines):  # после частично
            if lowered in line.lower() and index + 1 < len(lines):
                return lines[index + 1]
        return None

    total_eur = parse_sigma_amount(value_after('Общо спечелено'))
    if total_eur is None:
        for line in lines:
            if '€' in line and re.search(r'\d', line):
                candidate = parse_sigma_amount(line)
                if candidate and candidate > 0:
                    total_eur = candidate
                    break

    contracts = _first_int(value_after('Брой договори'))
    if contracts is None:
        match = re.search(r'(\d+)\s+договор', body_text)
        contracts = int(match.group(1)) if match else None

    institutions = _first_int(value_after('Институции платци'))

    sector = ''
    raw_sector = value_after('Основен сектор')
    if raw_sector:
        sector = _PERCENT_TAIL_RE.sub('', _CPV_RE.sub('', raw_sector)).strip()

    period = (value_after('Период') or '').strip()
    if not period:
        match = _PERIOD_RE.search(body_text)
        period = match.group() if match else ''

    return ProcurementSnapshot(
        result='hit',
        total_eur=total_eur,
        contracts=contracts,
        institutions=institutions,
        sector=sector[:255],
        period=period[:128],
        url=url,
    )


def _first_int(text: str | None) -> int | None:
    if not text:
        return None
    match = re.search(r'\d+', text)
    return int(match.group()) if match else None
