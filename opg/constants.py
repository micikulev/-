"""Домейн константи — финансиращи, роли, статуси, институции.

Старите скриптове държаха тази конфигурация в четири успоредни речника
(GRANT_SOURCES, GRANT_PROJECT_STARTS, GRANT_AMOUNT_PRIORITY, GRANT_COL_MAP)
плюс build_cols(). Добавянето на един финансиращ изискваше пипане на пет
места и мълчаливо чупеше следващата стъпка при разминаване. Тук всичко за
един финансиращ стои в един запис.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final

# ── Категории финансиране ────────────────────────────────────────────────────
# Разделението идва от анализа: „европейско финансиране" е само Еврофондове,
# ДФЗ е отделна категория, а всичко останало влиза в общото „грантове".
CATEGORY_EU: Final = 'eu'
CATEGORY_DFZ: Final = 'dfz'
CATEGORY_GRANT: Final = 'grant'


@dataclass(frozen=True, slots=True)
class GrantSource:
    """Един финансиращ и всичко нужно, за да бъде разчетен и обобщен.

    key            машинният ключ — с него се пази в базата
    label          изписването в gestapo.bg; по него се разпознава секцията
    short          късото име за заглавията на Excel колоните
    category       за обобщенията: eu / dfz / grant
    project_starts ключове, които бележат началото на НОВ проект
    amount_keys    ключове за сумата, по приоритет; без резервен вариант
    """

    key: str
    label: str
    short: str
    category: str
    project_starts: tuple[str, ...]
    amount_keys: tuple[str, ...]

    @property
    def amount_column(self) -> str:
        """Заглавието на колоната със сумата в изнесения Excel."""
        return f'{self.short} (€)'

    @property
    def count_column(self) -> str:
        """Заглавието на колоната с броя проекти в изнесения Excel."""
        return f'{self.short} бр. проекти'


# Изключени умишлено: „Социални услуги" (само удостоверения, без суми) и
# „Столична програма" (2017-2018, малко фирми, неотносимо).
# Обществените поръчки НЕ са тук — те идват от SIGMA.
GRANT_SOURCES: Final[tuple[GrantSource, ...]] = (
    GrantSource(
        key='eu_funds',
        label='Еврофондове',
        short='Еврофондове',
        category=CATEGORY_EU,
        project_starts=('Бенефициент по проект', 'Партньор по проект', 'ИСУН'),
        # „Общ бюджет" е реално усвоеното и има приоритет пред БФП.
        amount_keys=('Общ бюджет', 'БФП', 'Одобрен бюджет БФП'),
    ),
    GrantSource(
        key='erasmus',
        label='Еразъм+',
        short='Еразъм+',
        category=CATEGORY_GRANT,
        project_starts=('Партньор по проект', 'Бенефициент по проект', 'Категория'),
        amount_keys=('Бюджет',),
    ),
    GrantSource(
        key='dfz',
        label='Държавен фонд "Земеделие"',
        short='ДФЗ',
        category=CATEGORY_DFZ,
        project_starts=('Вид', 'Основание'),
        amount_keys=('Субсидия', 'Стойност'),
    ),
    GrantSource(
        # ВНИМАНИЕ: „Норвежи" не е печатна грешка тук — така е изписано в
        # gestapo.bg и по този низ се разпознава секцията. Поправянето му
        # на „Норвежки" би спряло разчитането.
        key='norway',
        label='Норвежи финансов механизъм',
        short='Норвежи мех.',
        category=CATEGORY_GRANT,
        project_starts=(
            'Партньор по проект',
            'Бенефициент по проект',
            'Минимална помощ по проект',
        ),
        amount_keys=('Бюджет', 'БФП'),
    ),
    GrantSource(
        key='tsa',
        label='Тръст за социална алтернатива',
        short='Тръст соц. алт.',
        category=CATEGORY_GRANT,
        project_starts=('Проект',),
        amount_keys=('Стойност',),
    ),
    GrantSource(
        key='active_citizens',
        label='Фонд "Активни граждани"',
        short='Активни граждани',
        category=CATEGORY_GRANT,
        project_starts=('Бенефициент по проект', 'Вх. №'),
        amount_keys=('Стойност',),
    ),
    GrantSource(
        key='lale',
        label='Фондация "Лале"',
        short='Фонд. Лале',
        category=CATEGORY_GRANT,
        project_starts=('Проект',),
        amount_keys=('Стойност',),
    ),
    GrantSource(
        key='america_for_bulgaria',
        label='Фондация "Америка за България"',
        short='Америка за България',
        category=CATEGORY_GRANT,
        project_starts=('Проект',),
        amount_keys=('Стойност',),
    ),
    GrantSource(
        key='covid19',
        label='Фонд "Обединени срещу Covid-19"',
        short='Covid-19 фонд',
        category=CATEGORY_GRANT,
        project_starts=('Проект',),
        amount_keys=('Стойност',),
    ),
    GrantSource(
        key='mott',
        label='Фондация "Чарлз Стюарт Мот"',
        short='Чарлз Мот',
        category=CATEGORY_GRANT,
        project_starts=('Проект',),
        amount_keys=('Стойност',),
    ),
)

GRANT_BY_KEY: Final[dict[str, GrantSource]] = {g.key: g for g in GRANT_SOURCES}
GRANT_BY_LABEL: Final[dict[str, GrantSource]] = {
    g.label.lower(): g for g in GRANT_SOURCES
}


def grants_in_category(category: str) -> tuple[GrantSource, ...]:
    """Всички финансиращи от дадена категория."""
    return tuple(g for g in GRANT_SOURCES if g.category == category)


# Курсове за превалутиране към EUR (фиксиран BGN, приблизителен USD).
GRANT_CURRENCY_RATES: Final[dict[str, float]] = {
    'лв': 1 / 1.95583,
    'лв.': 1 / 1.95583,
    'bgn': 1 / 1.95583,
    'eur': 1.0,
    '€': 1.0,
    'usd': 0.92,
}

# ── Роли ─────────────────────────────────────────────────────────────────────
# Заглавията в gestapo, които започват нова група участници.
ROLE_KEYWORDS: Final[tuple[str, ...]] = (
    'Управители',
    'Съдружници',
    'Едноличен собственик на капитала',
    'Едноличен собственик',
    'Представители на юридическо лице',
    'Представители',
    'Действителни собственици',
    'Съвет на директорите',
    'Изпълнителни директори',
    'Прокуристи',
    'Членове на УС',
    'Лице за контакт',
)

UNKNOWN_ROLE: Final = 'неизвестна'

# ── Статуси ──────────────────────────────────────────────────────────────────
# Ключова дума в реда → нормализиран статус.
STATUS_MAP: Final[dict[str, str]] = {
    'заличен': 'заличен търговец',
    'ликвидация': 'в ликвидация',
    'несъстоятелност': 'в несъстоятелност',
    'прекратена': 'прекратена',
    'неактивен': 'неактивен',
}

STATUS_ACTIVE: Final = 'развиващ дейност'

# Ключови думи, по които дружеството се смята за преустановило дейност.
INACTIVE_KEYWORDS: Final[tuple[str, ...]] = (
    'заличен',
    'несъстоят',
    'ликвидац',
    'прекратен',
    'неактивен',
)

# ── Публични институции ──────────────────────────────────────────────────────
# Вложени фирми с тези думи в наименованието не влизат в Цикъл 2 — иначе
# всяка община и всяко министерство става хъб, който свързва всички с всички.
INSTITUTION_KEYWORDS: Final[tuple[str, ...]] = (
    'ОБЩИНА', 'МИНИСТЕРСТВО', 'МИНИСТЕРСКИ СЪВЕТ', 'АГЕНЦИЯ',
    'ИЗПЪЛНИТЕЛНА АГЕНЦИЯ', 'ДЪРЖАВНА АГЕНЦИЯ', 'ОБЛАСТНА АДМИНИСТРАЦИЯ',
    'НАРОДНО СЪБРАНИЕ', 'ПРЕЗИДЕНТСТВО', 'ПРОКУРАТУРА', 'СЪДИЛИЩЕ',
    'НАЦИОНАЛНА АГЕНЦИЯ', 'КОМИСИЯ', 'УНИВЕРСИТЕТ', 'АКАДЕМИЯ',
    'БОЛНИЦА', 'МБАЛ', 'УМБАЛ', 'ДИСПАНСЕР', 'ПОЛИКЛИНИКА',
    'ЧИТАЛИЩЕ', 'МУЗЕЙ', 'ТЕАТЪР', 'ФИЛХАРМОНИЯ', 'ОПЕРА',
    'НАПОИТЕЛНИ СИСТЕМИ', 'БУЛГАРГАЗ', 'БДЖ', 'НОИ', 'НЗОК',
)

# ЕИК на държавни структури, общини, партии и НПО започва с 000.
STATE_EIK_PREFIX: Final = '000'
STATE_EIK_RE: Final = re.compile(r'^000\d{6}$')

# ── Типове връзки и групи ────────────────────────────────────────────────────
EDGE_FINANCIAL: Final = 'Финансова'
EDGE_STRUCTURAL: Final = 'Структурна'
EDGE_MIXED: Final = 'Смесена'

GROUP_ORGANIZER: Final = 'Организатор'
GROUP_KEY: Final = 'Ключов'
GROUP_ACTIVE: Final = 'Активен'
GROUP_MEMBER: Final = 'Участник'

# Цветовете се ползват в persons_report.xlsx и в HTML доклада.
GROUP_COLORS: Final[dict[str, tuple[str, str]]] = {
    GROUP_ORGANIZER: ('FF4444', 'FFFFFF'),
    GROUP_KEY: ('FF8C00', 'FFFFFF'),
    GROUP_ACTIVE: ('FFD700', '000000'),
    GROUP_MEMBER: ('E8F4FD', '000000'),
}

# ── Регулярни изрази за идентификатори ───────────────────────────────────────
EIK_RE: Final = re.compile(r'ЕИК[ :]*(\d{9,13})')
EGN_RE: Final = re.compile(r'ЕГН[ :]*(\d{10})')
