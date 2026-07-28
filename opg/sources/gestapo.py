"""Извличане на участници, роли и финансирания от gestapo.bg.

gestapo.bg е публичен агрегатор на данни от Търговския регистър и от
регистрите на публичното финансиране.

Разлика спрямо стария opg.py: при засечено блокиране не спим 30 минути в
процеса, а хвърляме RateLimitedError. Задачата в Celery се пренасрочва и
worker-ът остава свободен. Напредъкът е в базата, така че продължаването
след пренасрочване не губи нищо.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

import requests
from bs4 import BeautifulSoup

from opg.config import settings
from opg.constants import GRANT_BY_LABEL, GRANT_SOURCES, ROLE_KEYWORDS, UNKNOWN_ROLE
from opg.logging_utils import get_logger
from opg.normalize import detect_status, parse_money_eur
from opg.sources.errors import RateLimitedError, SourceError

log = get_logger(__name__)


# ══════════════════════════════════════════════════════════════════════════════
# РЕЗУЛТАТИ
# ══════════════════════════════════════════════════════════════════════════════
@dataclass(slots=True)
class ScrapedPerson:
    """Участник, намерен в страницата на дружеството.

    is_firm различава юридическите лица — от тях се строи шапката (Цикъл 2).
    """

    name: str
    role: str
    person_id: str | None = None
    org_count: int | None = None
    is_firm: bool = False
    firm_eik: str | None = None


@dataclass(slots=True)
class ScrapedGrant:
    """Обобщено финансиране от един източник."""

    source_key: str
    amount_eur: float
    project_count: int


@dataclass(slots=True)
class FirmSnapshot:
    """Всичко, извлечено за едно дружество при едно посещение."""

    result: str  # hit | miss | error
    name: str | None = None
    status: str = ''
    people: list[ScrapedPerson] = field(default_factory=list)
    grants: list[ScrapedGrant] = field(default_factory=list)
    error: str | None = None

    @property
    def grants_total_eur(self) -> float:
        return round(sum(g.amount_eur for g in self.grants), 2)

    @property
    def persons(self) -> list[ScrapedPerson]:
        """Само физическите лица."""
        return [p for p in self.people if not p.is_firm]

    @property
    def nested_firms(self) -> list[ScrapedPerson]:
        """Само юридическите лица — кандидати за шапката."""
        return [p for p in self.people if p.is_firm]


# ══════════════════════════════════════════════════════════════════════════════
# РАЗПОЗНАВАНЕ НА БЛОКИРАНЕ
# ══════════════════════════════════════════════════════════════════════════════
_RATE_LIMIT_MARKERS = (
    'достигнат е максимално допустимият брой заявки',
    'временно блокиран',
    'temporarily blocked',
    'too many requests',
)


def is_rate_limited(text: str, status_code: int = 200) -> bool:
    """Дали източникът ни е спрял."""
    if status_code == 429:
        return True
    head = text[:2000].lower()
    return any(marker in head for marker in _RATE_LIMIT_MARKERS)


# ══════════════════════════════════════════════════════════════════════════════
# РАЗЧИТАНЕ НА УЧАСТНИЦИ
# ══════════════════════════════════════════════════════════════════════════════
_PERSON_HREF_RE = re.compile(r'[?&]person=(\d+)')
_ORG_HREF_RE = re.compile(r'name_org=(\d{9,})')
_ORG_COUNT_RE = re.compile(r'Участва в (\d+)')


def extract_people(soup) -> list[ScrapedPerson]:
    """Извлича участниците заедно с ролята, под която са изброени.

    Ролята идва от <b> заглавие („Управители", „Съдружници" ...), което важи
    за всички следващи връзки, докато не дойде ново заглавие.
    """
    people: list[ScrapedPerson] = []
    current_role = UNKNOWN_ROLE
    seen: set[tuple[str, str]] = set()

    for element in soup.descendants:
        if not hasattr(element, 'name'):
            continue

        if element.name == 'b':
            text = element.get_text(strip=True)
            if any(keyword in text for keyword in ROLE_KEYWORDS):
                current_role = text
            continue

        if element.name != 'a':
            continue

        href = element.get('href', '')

        # ── Физическо лице ───────────────────────────────────────────────────
        person_match = _PERSON_HREF_RE.search(href)
        if person_match:
            person_id = person_match.group(1)
            name = ' '.join(element.get_text().split()).strip()
            if not name:
                continue
            org_count = None
            for sibling in element.next_siblings:
                match = _ORG_COUNT_RE.search(str(sibling))
                if match:
                    org_count = int(match.group(1))
                    break
            key = (person_id, current_role)
            if key not in seen:
                seen.add(key)
                people.append(
                    ScrapedPerson(
                        name=name,
                        role=current_role,
                        person_id=person_id,
                        org_count=org_count,
                    )
                )
            continue

        # ── Юридическо лице ──────────────────────────────────────────────────
        org_match = _ORG_HREF_RE.search(href)
        if org_match and 'person=' not in href:
            firm_eik = org_match.group(1)
            link_text = ' '.join(element.get_text().split()).strip()
            if link_text == firm_eik or link_text.isdigit():
                # Връзката показва ЕИК-а, а не наименованието — вземаме го от
                # предходната връзка към същата организация.
                previous = element.find_previous('a', href=re.compile(r'[?&]org=\d+'))
                name = ' '.join(previous.get_text().split()).strip() if previous else firm_eik
            else:
                name = link_text
            if not name:
                continue
            key = (firm_eik, current_role)
            if key not in seen:
                seen.add(key)
                people.append(
                    ScrapedPerson(
                        name=name,
                        role=current_role,
                        is_firm=True,
                        firm_eik=firm_eik,
                    )
                )

    return people


# ══════════════════════════════════════════════════════════════════════════════
# РАЗЧИТАНЕ НА ФИНАНСИРАНИЯ
# ══════════════════════════════════════════════════════════════════════════════
_SHOW_HIDE_RE = re.compile(r'\s*(Покажи|Скрий)\s*')


def _value_after(tag) -> str:
    """Стойността, която следва <b>Ключ</b> в страницата.

    Не може да се ползва get_text(separator='\\n') — той разделя ключа от
    стойността и двете се озовават на различни редове.
    """
    for sibling in tag.next_siblings:
        if hasattr(sibling, 'name') and sibling.name == 'b':
            break  # нов ключ
        raw = (
            sibling.get_text(separator=' ', strip=True)
            if hasattr(sibling, 'get_text')
            else str(sibling)
        )
        raw = _SHOW_HIDE_RE.sub('', raw.strip().lstrip(':').strip()).strip()
        raw = raw.split('\n')[0].strip()
        if raw:
            return raw
    return ''


def extract_grants(soup) -> list[ScrapedGrant]:
    """Извлича финансиранията. Обществените поръчки се пропускат — те са в SIGMA.

    Структурата в страницата е плоска последователност от <b>Ключ</b>: Стойност:

        <b>Еврофондове</b>: 5 проекта
        <b>ИСУН</b>: BG051PO001...
        <b>Одобрен бюджет БФП</b>: 17 279,00 лв

    Затова обхождаме <b> таговете и следим кой финансиращ е активен и кога
    започва нов проект в рамките му.
    """
    totals: dict[str, list[float]] = {}
    current_source = None
    current_project: dict[str, str] = {}

    def flush_project() -> None:
        """Взима сумата на текущия проект по конкретния приоритет.

        Без резервен вариант: ако конфигурираните ключове не намерят сума,
        проектът се пропуска и се логва, за да може да се диагностицира.
        """
        nonlocal current_project
        if not current_project or current_source is None:
            return
        for key in current_source.amount_keys:
            value = current_project.get(key, '')
            if value:
                amount = parse_money_eur(value)
                if amount > 0:
                    totals.setdefault(current_source.key, []).append(amount)
                    return
        log.warning(
            '[%s] Не е намерена сума. Намерени ключове: %s',
            current_source.label,
            list(current_project),
        )

    for tag in soup.find_all('b'):
        key = tag.get_text(strip=True)
        if not key:
            continue
        value = _value_after(tag)

        # Нов финансиращ?
        source = GRANT_BY_LABEL.get(key.lower())
        if source is not None:
            flush_project()
            current_project = {}
            current_source = source
            continue

        if current_source is None:
            continue

        # Нов проект в рамките на текущия финансиращ? Затваряме предишния само
        # ако вече е събрал някаква сума — иначе разкъсваме проект на две.
        if (
            key in current_source.project_starts
            and current_project
            and any(parse_money_eur(v) > 0 for v in current_project.values())
        ):
            flush_project()
            current_project = {}

        if value:
            current_project[key] = value

    flush_project()

    return [
        ScrapedGrant(
            source_key=source.key,
            amount_eur=round(sum(amounts), 2),
            project_count=len(amounts),
        )
        for source in GRANT_SOURCES
        if (amounts := totals.get(source.key))
    ]


# ══════════════════════════════════════════════════════════════════════════════
# КЛИЕНТ
# ══════════════════════════════════════════════════════════════════════════════
class GestapoClient:
    """HTTP клиент към gestapo.bg с разпознаване на блокиране.

    Ползва се като контекстен мениджър, за да се затваря сесията:

        with GestapoClient() as client:
            snapshot = client.fetch_firm('131086308')
    """

    def __init__(self, base_url: str | None = None) -> None:
        self.base_url = (base_url or settings.gestapo_base_url).rstrip('/')
        self.session = requests.Session()
        self.session.headers.update({
            'User-Agent': settings.user_agent,
            'Accept-Language': 'bg-BG,bg;q=0.9',
            'Accept': 'text/html,application/xhtml+xml',
            'Referer': f'{self.base_url}/',
        })

    def __enter__(self) -> GestapoClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self.session.close()

    def _get(self, url: str) -> requests.Response:
        """GET с повторни опити. Хвърля при блокиране, не спи."""
        last_error = ''
        for attempt in range(1, settings.max_retries + 1):
            try:
                response = self.session.get(url, timeout=settings.http_timeout)
            except requests.Timeout:
                last_error = 'изтекло време за отговор'
                continue
            except requests.RequestException as exc:
                raise SourceError(f'Мрежова грешка: {exc}') from exc

            if is_rate_limited(response.text, response.status_code):
                raise RateLimitedError(
                    'gestapo.bg е ограничил достъпа',
                    retry_after=settings.rate_limit_wait,
                )
            if response.status_code == 200:
                return response
            last_error = f'HTTP {response.status_code}'
            log.debug('Опит %d/%d за %s: %s', attempt, settings.max_retries, url, last_error)

        raise SourceError(f'Неуспешно зареждане след {settings.max_retries} опита: {last_error}')

    def fetch_firm(self, eik: str) -> FirmSnapshot:
        """Взема наименование, статус, участници и финансирания за един ЕИК."""
        url = f'{self.base_url}/Search?page=1&name_org={eik}'
        try:
            response = self._get(url)
        except SourceError as exc:
            return FirmSnapshot(result='error', error=str(exc))

        soup = BeautifulSoup(response.text, 'html.parser')
        body_text = soup.get_text(separator='\n')

        # Търсенето връща и частични съвпадения — проверяваме, че ЕИК-ът наистина
        # присъства, иначе бихме приписали чужди данни на дружеството.
        found = (
            f'ЕИК/ПИК: {eik}' in body_text
            or bool(soup.find('a', href=re.compile(rf'name_org={eik}&')))
            or bool(soup.find('a', href=re.compile(rf'name_org={eik}$')))
        )
        if not found:
            return FirmSnapshot(result='miss')

        name = self._extract_name(soup, body_text, eik)
        eik_link = soup.find('a', href=re.compile(rf'name_org={eik}[&$]'))
        row = eik_link.find_parent('tr') if eik_link else None

        # Участниците са в реда на дружеството, но финансиранията са в друга
        # клетка на таблицата — затова на extract_grants подаваме целия soup.
        return FirmSnapshot(
            result='hit',
            name=name,
            status=detect_status(body_text.lower()),
            people=extract_people(row if row is not None else soup),
            grants=extract_grants(soup),
        )

    @staticmethod
    def _extract_name(soup, body_text: str, eik: str) -> str | None:
        """Наименованието на дружеството или None, ако страницата не го дава.

        None означава „запази досегашното" — никога не изтриваме наименование,
        което вече имаме, само защото източникът мълчи.
        """
        name = None
        eik_link = soup.find('a', href=re.compile(rf'name_org={eik}[&$]'))
        if eik_link:
            cell = eik_link.find_parent('td')
            if cell:
                for tag in cell.find_all('b'):
                    if 'Наименование' in tag.get_text():
                        sibling = tag.next_sibling
                        if sibling:
                            text = re.split(
                                r'[\n\r]|<[a-z]',
                                str(sibling).strip().lstrip(':').strip(),
                            )[0]
                            text = re.sub(r'\s+', ' ', text).strip()
                            if text and len(text) > 1 and not text.isdigit():
                                name = text
                        break

        if not name:
            position = body_text.find(f'ЕИК/ПИК: {eik}')
            if position >= 0:
                context = body_text[max(0, position - 50):position + 400]
                match = re.search(r'Наименование[*\s:]+([^\n]+)', context)
                if match:
                    name = re.sub(r'\s+', ' ', match.group(1).strip().lstrip('*:').strip())

        if name and (name == eik or name.isdigit()):
            return None
        return name
