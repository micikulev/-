"""HTTP клиент към справочното API.

Разлика спрямо gestapo и sigma: тук не обхождаме чужд сайт, а говорим със свой
софтуер. Затова няма пауза между заявките, няма разпознаване на блокиране по
текста на страницата и няма браузър. Работи се на групи — една заявка носи
отговор за до 200 дружества.

ТАЙНИ. Адресът и ключът идват само от средата и не се логват. Всяко съобщение
за грешка минава през `_redact`, защото стига до дневника, до таблицата jobs и
до екрана на настолния клиент. requests слага адреса в текста на мрежовите си
изключения — точно затова заместването е тук, а не по местата на извикване.
"""
from __future__ import annotations

from typing import Any

import requests

from opg.config import settings
from opg.logging_utils import get_logger
from opg.sources.errors import RateLimitedError, SourceError

log = get_logger(__name__)

# Пределът на /resolve/bulk откъм API-то. По-голяма група получава 413.
MAX_BULK_ITEMS = 200

# Заместител на адреса и ключа в съобщенията за грешка.
REDACTED = '<справочно API>'


class CompanyInfoClient:
    """Клиент към справочното API.

    Ползва се като контекстен мениджър, за да се затваря сесията:

        with CompanyInfoClient() as client:
            results = client.resolve_bulk([{'eik': '131086308'}])

    Хвърля SourceError при отказ и RateLimitedError при 429/503 — задачата в
    Celery ги различава и пренасрочва само второто.
    """

    def __init__(
        self,
        base_url: str | None = None,
        token: str | None = None,
        timeout: int | None = None,
    ) -> None:
        self.base_url = (base_url or settings.companyinfo_url).rstrip('/')
        self._token = token if token is not None else settings.companyinfo_token_value
        self.timeout = timeout or settings.companyinfo_timeout

        if not self.base_url:
            raise SourceError(
                'Справочното API не е настроено — задай OPG_COMPANYINFO_URL в .env'
            )

        self.session = requests.Session()
        self.session.headers.update({
            'Accept': 'application/json',
            'Content-Type': 'application/json',
            # User-Agent НЕ е излишен, макар отсреща да е наш софтуер: пред него
            # обикновено стои CDN/WAF, който отказва заявки без браузърен агент
            # с 403 „Request forbidden by administrative rules" — още преди те
            # да стигнат до API-то и независимо от ключа.
            'User-Agent': settings.user_agent,
        })
        # Празен ключ е допустим: API-то може да е пуснато без автентикация в
        # затворена мрежа. Тогава просто не изпращаме заглавката.
        if self._token:
            self.session.headers['Authorization'] = f'Bearer {self._token}'

    def __enter__(self) -> CompanyInfoClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def close(self) -> None:
        self.session.close()

    # ── Тайни ────────────────────────────────────────────────────────────────
    def _secrets(self) -> list[str]:
        """Всички изписвания на адреса и ключа, които може да се появят в текст.

        requests не пише адреса само в един вид: в изключението за връзка е
        „host='hostname', port=8443", тоест без схемата И без порта. Затова се
        замества и голото име на хоста, а не само пълният адрес — иначе точно
        мрежовата грешка, която най-често стига до екрана, го изнася навън.
        Дългите изписвания са първи, за да не отреже късото парче от дългото.
        """
        needles: set[str] = set()
        if self.base_url:
            netloc = self.base_url.split('://', 1)[-1].split('/', 1)[0]
            needles.update({self.base_url, netloc, netloc.rsplit(':', 1)[0]})
        if self._token:
            needles.add(self._token)
        needles.discard('')
        return sorted(needles, key=len, reverse=True)

    def _redact(self, text: str) -> str:
        """Маха адреса и ключа от текст, който ще бъде видян от човек."""
        cleaned = text
        for secret in self._secrets():
            cleaned = cleaned.replace(secret, REDACTED)
        return cleaned

    # ── Заявки ───────────────────────────────────────────────────────────────
    def _request(self, method: str, path: str, payload: dict | None = None) -> Any:
        """Една заявка с повторни опити при мрежов проблем или 5xx."""
        url = f'{self.base_url}{path}'
        last_error = ''

        for attempt in range(1, settings.max_retries + 1):
            try:
                response = self.session.request(
                    method, url, json=payload, timeout=self.timeout
                )
            except requests.Timeout:
                last_error = 'изтекло време за отговор'
                log.debug('Опит %d/%d за %s: %s', attempt, settings.max_retries, path, last_error)
                continue
            except requests.RequestException as exc:
                raise SourceError(
                    f'Справочното API е недостъпно: {self._redact(str(exc))}'
                ) from exc

            if response.status_code in (429, 503):
                raise RateLimitedError(
                    'Справочното API е ограничило достъпа',
                    retry_after=_retry_after(response),
                )
            if response.status_code in (401, 403):
                raise SourceError(self._redact(_denied_reason(response)))
            if response.status_code >= 500:
                last_error = f'HTTP {response.status_code}'
                log.debug('Опит %d/%d за %s: %s', attempt, settings.max_retries, path, last_error)
                continue
            if response.status_code >= 400:
                raise SourceError(
                    f'Справочното API отказа {path}: HTTP {response.status_code} '
                    f'{self._redact(_error_text(response))}'
                )

            try:
                return response.json()
            except ValueError as exc:
                raise SourceError(
                    f'Справочното API върна нечетим отговор за {path}'
                ) from exc

        raise SourceError(
            f'Неуспешна заявка към {path} след {settings.max_retries} опита: {last_error}'
        )

    # ── Състояние ────────────────────────────────────────────────────────────
    def healthy(self) -> bool:
        """Отговаря ли API-то. Не хвърля — ползва се за проверка преди работа."""
        try:
            self._request('GET', '/healthz')
        except (SourceError, RateLimitedError) as exc:
            log.warning('Справочното API не отговаря: %s', exc)
            return False
        return True

    def stats(self) -> dict[str, Any]:
        """Какви данни държи API-то и колко са пресни.

        Полезно е преди анализ: показва до коя дата е внесен регистърът, кога е
        обран списъкът на НАП и докъде стигат плащанията по СЕБРА. Старите данни
        не са грешка, но правят анализа стар — точно както при списъка на НАП.
        """
        payload = self._request('GET', '/stats')
        return payload if isinstance(payload, dict) else {}

    # ── Дружества ────────────────────────────────────────────────────────────
    def resolve_bulk(
        self,
        items: list[dict[str, str]],
        include_funding: bool | None = None,
        include_sebra: bool | None = None,
        sources: list[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Разпознава група дружества с една заявка.

        Връща по един резултат на подаден елемент, в същия ред. Празен вход
        връща празен списък, без да се ходи до мрежата.
        """
        if not items:
            return []
        if len(items) > MAX_BULK_ITEMS:
            raise SourceError(
                f'Групата е {len(items)} дружества при таван {MAX_BULK_ITEMS}'
            )

        payload: dict[str, Any] = {
            'items': items,
            'include_funding': (
                settings.companyinfo_include_funding
                if include_funding is None
                else include_funding
            ),
            'include_sebra': (
                settings.companyinfo_include_sebra
                if include_sebra is None
                else include_sebra
            ),
        }
        chosen = settings.companyinfo_sources if sources is None else sources
        # Празен списък значи „всички настроени източници". Стойността по
        # подразбиране ограничава до локалното копие на регистъра: така не
        # харчим нито обхождания на чужди сайтове, нито платени заявки.
        if chosen:
            payload['sources'] = chosen

        answer = self._request('POST', '/resolve/bulk', payload)
        results = answer.get('results') if isinstance(answer, dict) else None
        if not isinstance(results, list):
            raise SourceError('Справочното API върна отговор без „results"')

        if len(results) != len(items):
            # Документирано е, че редът и броят съвпадат с входа. Ако това се
            # промени, връзката резултат→дружество се къса мълчаливо.
            raise SourceError(
                f'Справочното API върна {len(results)} резултата за {len(items)} дружества'
            )
        return results

    def person(self, indent: str) -> dict[str, Any] | None:
        """В кои дружества участва лицето с този indent.

        indent е устойчивият идентификатор на лицето от регистъра. Връща None,
        когато регистърът не познава лицето.
        """
        if not indent:
            return None
        answer = self._request(
            'POST',
            '/fetch',
            {'source': 'local', 'kind': 'person', 'indent': indent},
        )
        if not isinstance(answer, dict):
            return None
        if answer.get('status') != 'ok':
            return None
        record = answer.get('person')
        return record if isinstance(record, dict) else None

    # ── Публични пари ────────────────────────────────────────────────────────
    def debtors(self, eiks: list[str] | None = None) -> dict[str, Any]:
        """Списъкът на длъжниците към НАП — целият или само за подадени ЕИК.

        Празен списък от ЕИК означава целия национален списък. Връщат се само
        вписаните: липсата на ЕИК значи „не е в списъка", не „няма задължения".
        """
        payload = {'eiks': eiks or []}
        answer = self._request('POST', '/nra/debtors', payload)
        return answer if isinstance(answer, dict) else {}

    def sebra_payments(
        self,
        eiks: list[str] | None = None,
        include_series: bool = False,
    ) -> dict[str, Any]:
        """Плащанията от държавния бюджет по СЕБРА, обобщени по дружество.

        include_series добавя месечните редове — не ги искаме при обхождане,
        защото утежняват заявката, а анализът ползва само общата сума.
        """
        payload = {'eiks': eiks or [], 'include_series': include_series}
        answer = self._request('POST', '/sebra/payments', payload)
        return answer if isinstance(answer, dict) else {}


def _denied_reason(response: requests.Response) -> str:
    """Кой е отказал достъпа — API-то или нещо пред него.

    Разликата има значение за човека отсреща: сгрешен ключ се оправя в .env, а
    403 от CDN/WAF пред API-то се оправя другаде и ключът няма нищо общо.
    Различаваме ги по отговора: API-то отговаря с JSON, а посредникът — с HTML.
    """
    from_api = 'json' in response.headers.get('Content-Type', '').lower()

    if response.status_code == 401 and from_api:
        return 'Справочното API отхвърли ключа — провери OPG_COMPANYINFO_TOKEN'
    if from_api:
        return (
            f'Справочното API отказа достъп (HTTP {response.status_code}): '
            f'{_error_text(response)}'
        )
    return (
        f'Достъпът е отказан с HTTP {response.status_code} ОЩЕ ПРЕДИ справочното '
        'API — отговорът не идва от него, а от посредник пред него (CDN, WAF или '
        'обратен пълномощник). Ключът няма нищо общо; провери правилата за достъп '
        'до адреса.'
    )


def _retry_after(response: requests.Response) -> int:
    """Колко да изчакаме, според заглавката Retry-After."""
    raw = response.headers.get('Retry-After', '')
    try:
        seconds = int(float(raw))
    except (TypeError, ValueError):
        return settings.rate_limit_wait
    return seconds if seconds > 0 else settings.rate_limit_wait


def _error_text(response: requests.Response) -> str:
    """Съобщението за грешка от API-то, ако е дало такова."""
    try:
        payload = response.json()
    except ValueError:
        return response.text[:200]
    if isinstance(payload, dict) and payload.get('error'):
        return str(payload['error'])[:200]
    return ''
