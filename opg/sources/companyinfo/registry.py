"""Адаптер „регистър": дружества, вписани лица и роли, ЗДДС.

Разчита отговора на груповата заявка до структурите, с които работи
конвейерът. Не пипа базата и не ходи до мрежата — заради това целият модул е
проверим с подадени наготово отговори.

ТРИ НЕЩА, КОИТО СИ СТРУВА ДА СЕ ЗНАЯТ
──────────────────────────────────────
1.  `indent` е устойчивият идентификатор на лицето от регистъра. За физическо
    лице е хеш на ЕГН, за юридическо — самият ЕИК. По това ги различаваме:
    ЕИК е 9 или 13 цифри, хешът е 64 шестнадесетични знака.

2.  Ролите тук идват в единствено число („управител"), а от gestapo — като
    заглавия в множествено („Управители"). Привеждаме ги към речника на
    gestapo, за да не се появява едно и също участие под две имена в
    изнесените файлове. Делът на съдружника се отрязва от ролята: моделът на
    проекта не пази дялове, а иначе всеки различен дял ставаше отделна роля.

3.  Финансиранията идват непълни — виж коментара при FUNDING_AMOUNT_FIELDS.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from opg.constants import GRANT_BY_LABEL, STATUS_ACTIVE, UNKNOWN_ROLE
from opg.logging_utils import get_logger
from opg.normalize import (
    clean_eik,
    detect_status,
    is_valid_eik,
    norm_name,
    parse_money_eur,
    safe_float,
    safe_int,
    safe_str,
)
from opg.sources.companyinfo.public_money import SebraRecord, parse_sebra_observation

log = get_logger(__name__)


# ══════════════════════════════════════════════════════════════════════════════
# РЕЗУЛТАТИ
# ══════════════════════════════════════════════════════════════════════════════
@dataclass(slots=True)
class RegistryPerson:
    """Лице, вписано в дружеството.

    is_firm различава юридическите лица — от тях се строи шапката, както при
    gestapo. org_count се попълва само ако е поискана справка по лице.
    """

    name: str
    role: str
    indent: str | None = None
    is_firm: bool = False
    firm_eik: str | None = None
    org_count: int | None = None


@dataclass(slots=True)
class RegistryGrant:
    """Обобщено финансиране от един източник."""

    source_key: str
    amount_eur: float
    project_count: int


@dataclass(slots=True)
class RegistrySnapshot:
    """Всичко, извлечено за едно дружество от един отговор."""

    result: str  # hit | miss | blocked | error
    eik: str = ''
    name: str | None = None
    status: str = ''
    legal_form: str = ''
    vat_number: str = ''
    vat_registered: bool | None = None
    vat_status: str = ''
    people: list[RegistryPerson] = field(default_factory=list)
    grants: list[RegistryGrant] = field(default_factory=list)
    sebra: SebraRecord | None = None
    source: str = ''
    error: str | None = None

    @property
    def persons(self) -> list[RegistryPerson]:
        """Само физическите лица."""
        return [p for p in self.people if not p.is_firm]

    @property
    def nested_firms(self) -> list[RegistryPerson]:
        """Само юридическите лица — кандидати за шапката."""
        return [p for p in self.people if p.is_firm]

    @property
    def grants_total_eur(self) -> float:
        return round(sum(g.amount_eur for g in self.grants), 2)


@dataclass(slots=True)
class PersonCompany:
    """Едно дружество от справката „в кои дружества участва лицето"."""

    eik: str
    name: str
    legal_form: str = ''
    roles: list[str] = field(default_factory=list)


@dataclass(slots=True)
class PersonRecord:
    """Справка по лице: устойчив идентификатор, име и всички дружества."""

    indent: str
    name: str
    companies: list[PersonCompany] = field(default_factory=list)

    @property
    def company_count(self) -> int:
        return len(self.companies)


# ══════════════════════════════════════════════════════════════════════════════
# СЪСТОЯНИЕ НА РЕЗУЛТАТА
# ══════════════════════════════════════════════════════════════════════════════
# „blocked" не е грешка, а временно състояние: източникът зад API-то ни е спрял.
# Такова дружество остава непроверено и се хваща при следващото пускане, докато
# „error" и „miss" се записват като проверени, за да не блокират обхода завинаги.
_BLOCKED_STATUSES = frozenset({'blocked', 'rate_limited', 'provider_down'})


def _result_of(status: str) -> str:
    if status == 'ok':
        return 'hit'
    if status == 'not_found':
        return 'miss'
    if status in _BLOCKED_STATUSES:
        return 'blocked'
    return 'error'


# ══════════════════════════════════════════════════════════════════════════════
# СТАТУС НА ДРУЖЕСТВОТО
# ══════════════════════════════════════════════════════════════════════════════
# API-то дава и суров статус, и нормализиран. Нормализираният е за предпочитане:
# суровият е различен низ при всеки източник, а по него се решава дали
# дружеството се брои за действащо.
_STATUS_BY_NORMALIZED = {
    'active': STATUS_ACTIVE,
    'inactive': 'неактивен',
    'bankruptcy': 'в несъстоятелност',
    'liquidation': 'в ликвидация',
    'struck_off': 'заличен търговец',
}


def _status_of(company: dict[str, Any]) -> str:
    """Статусът на дружеството или празно, ако източникът мълчи.

    Празното е важно: `detect_status` връща „развиващ дейност" за всичко, което
    не разпознае, а мълчанието на източника не е основание да обявим заличено
    дружество за действащо.
    """
    normalized = safe_str(company.get('status_normalized')).lower()
    if normalized in _STATUS_BY_NORMALIZED:
        return _STATUS_BY_NORMALIZED[normalized]
    raw = safe_str(company.get('status'))
    return detect_status(raw) if raw else ''


# ══════════════════════════════════════════════════════════════════════════════
# РОЛИ
# ══════════════════════════════════════════════════════════════════════════════
# Регистърът изписва ролята за едно лице („управител"), gestapo — заглавие на
# група („Управители"). Привеждаме към речника на gestapo (ROLE_KEYWORDS), за да
# не се раздвоява една и съща роля в изнесените файлове. Непозната роля се пази
# както е дошла — по-добре необичайно изписване, отколкото загубено участие.
REGISTRY_ROLE_MAP: dict[str, str] = {
    'управител': 'Управители',
    'съдружник': 'Съдружници',
    'едноличен собственик на капитала': 'Едноличен собственик на капитала',
    'едноличен търговец': 'Едноличен собственик на капитала',
    'представител': 'Представители',
    'прокурист': 'Прокуристи',
    'действителен собственик': 'Действителни собственици',
    'член на съвет на директорите': 'Съвет на директорите',
    'изпълнителен директор': 'Изпълнителни директори',
    'член на управителен съвет': 'Членове на УС',
    'член на надзорен съвет': 'Членове на НС',
    'неограничено отговорен съдружник': 'Съдружници',
    'ограничено отговорен съдружник': 'Съдружници',
    'ликвидатор': 'Ликвидатори',
    'синдик': 'Синдици',
}

# „съдружник (дял 2500)" → „съдружник". Дялът не се пази в модела, а иначе
# всяка различна стойност ставаше отделна роля и отделен ред в participations.
_SHARE_SUFFIX_RE = re.compile(r'\s*\(дял[^)]*\)\s*$', re.IGNORECASE)


def normalize_role(role: Any) -> str:
    """Ролята по речника на gestapo, без дела на съдружника."""
    text = _SHARE_SUFFIX_RE.sub('', safe_str(role)).strip()
    if not text:
        return UNKNOWN_ROLE
    mapped = REGISTRY_ROLE_MAP.get(text.lower())
    if mapped:
        return mapped
    return text[:1].upper() + text[1:]


# ══════════════════════════════════════════════════════════════════════════════
# ФИНАНСИРАНИЯ
# ══════════════════════════════════════════════════════════════════════════════
# ВНИМАНИЕ — НЕПЪЛНИ ДАННИ. Разчитачът от страната на API-то изнася само тези
# три полета със суми. Те покриват Еврофондове, но НЕ покриват ключовете на
# останалите финансиращи („Бюджет" при Еразъм+, „Субсидия" и „Стойност" при ДФЗ
# и фондациите) — за тях сумата се връща празна.
#
# Затова финансиранията оттук са изключени по подразбиране
# (OPG_COMPANYINFO_INCLUDE_FUNDING=false): включени наивно, те биха оставили ДФЗ
# и грантовете на нула и биха класифицирали дружествата като „структурни".
# Пълните суми идват от обхождането на gestapo. Ако разчитачът на API-то бъде
# допълнен с останалите ключове, това ограничение отпада.
FUNDING_AMOUNT_FIELDS: dict[str, str] = {
    'Общ бюджет': 'total_budget',
    'БФП': 'grant_amount',
    'Одобрен бюджет БФП': 'approved_grant',
}


def parse_funding(funding: dict[str, Any] | None) -> list[RegistryGrant]:
    """Обобщава финансиранията по източник.

    Проект без разчетена сума се пропуска и се логва — точно както при gestapo.
    Мълчаливата нула е по-опасна от липсващия ред: тя изглежда като „няма пари".
    """
    if not funding:
        return []

    grants: list[RegistryGrant] = []
    for funder in funding.get('funders') or []:
        if not isinstance(funder, dict):
            continue
        source = GRANT_BY_LABEL.get(safe_str(funder.get('name')).lower())
        if source is None:
            continue

        amounts: list[float] = []
        skipped = 0
        for project in funder.get('grants') or []:
            if not isinstance(project, dict):
                continue
            amount = _project_amount(project, source.amount_keys)
            if amount > 0:
                amounts.append(amount)
            else:
                skipped += 1

        if not amounts:
            if skipped:
                log.warning(
                    '[%s] %d проекта без разчетена сума — API-то не изнася този '
                    'ключ. Сумите за този финансиращ идват от gestapo.',
                    source.label, skipped,
                )
            continue
        if skipped:
            log.debug('[%s] %d проекта без сума', source.label, skipped)

        grants.append(
            RegistryGrant(
                source_key=source.key,
                amount_eur=round(sum(amounts), 2),
                project_count=len(amounts),
            )
        )
    return grants


def _project_amount(project: dict[str, Any], amount_keys: tuple[str, ...]) -> float:
    """Сумата на един проект по приоритета на финансиращия."""
    for key in amount_keys:
        field_name = FUNDING_AMOUNT_FIELDS.get(key)
        if field_name is None:
            continue
        amount = parse_money_eur(project.get(field_name))
        if amount > 0:
            return amount
    return 0.0


# ══════════════════════════════════════════════════════════════════════════════
# ЛИЦА
# ══════════════════════════════════════════════════════════════════════════════
def parse_people(company: dict[str, Any]) -> list[RegistryPerson]:
    """Вписаните лица — управление и собственост в един списък.

    API-то ги дава в два списъка (`people` за управлението, `owners` за
    собствеността). За мрежата разликата е в ролята, не в списъка, затова тук
    се сливат. Едно лице с една и съща роля не се повтаря.
    """
    people: list[RegistryPerson] = []
    seen: set[tuple[str, str]] = set()

    for group in ('people', 'owners'):
        for entry in company.get(group) or []:
            if not isinstance(entry, dict):
                continue
            name = ' '.join(safe_str(entry.get('name')).split())
            if not name:
                continue

            indent = safe_str(entry.get('indent')) or None
            role = normalize_role(entry.get('role'))
            # Юридическо лице: indent-ът е самият ЕИК. За физическо е хеш и
            # никога не изглежда като ЕИК.
            is_firm = bool(indent) and is_valid_eik(indent)

            key = (indent or norm_name(name), role)
            if key in seen:
                continue
            seen.add(key)

            people.append(
                RegistryPerson(
                    name=name,
                    role=role,
                    indent=indent,
                    is_firm=is_firm,
                    firm_eik=clean_eik(indent) if is_firm else None,
                )
            )
    return people


def parse_person_record(record: dict[str, Any] | None) -> PersonRecord | None:
    """Разчита справката „в кои дружества участва лицето"."""
    if not record:
        return None
    indent = safe_str(record.get('indent'))
    if not indent:
        return None

    companies: list[PersonCompany] = []
    for entry in record.get('companies') or []:
        if not isinstance(entry, dict):
            continue
        eik = clean_eik(entry.get('uic'))
        if not is_valid_eik(eik):
            continue
        roles = [
            normalize_role(role.get('position'))
            for role in entry.get('roles') or []
            if isinstance(role, dict) and safe_str(role.get('position'))
        ]
        companies.append(
            PersonCompany(
                eik=eik,
                name=' '.join(safe_str(entry.get('name')).split()),
                legal_form=safe_str(entry.get('legal_form')),
                roles=sorted(set(roles)),
            )
        )

    return PersonRecord(
        indent=indent,
        name=' '.join(safe_str(record.get('name')).split()),
        companies=companies,
    )


# ══════════════════════════════════════════════════════════════════════════════
# ДРУЖЕСТВО
# ══════════════════════════════════════════════════════════════════════════════
def parse_company(item: dict[str, Any]) -> RegistrySnapshot:
    """Разчита един резултат от груповата заявка."""
    status = safe_str(item.get('status'))
    result = _result_of(status)
    eik = clean_eik(item.get('eik')) or clean_eik(item.get('input_eik'))
    source = safe_str(item.get('source'))

    if result != 'hit':
        return RegistrySnapshot(
            result=result,
            eik=eik,
            source=source,
            error=safe_str(item.get('error')) or None,
        )

    company = item.get('company')
    if not isinstance(company, dict):
        # Състояние „ok" без данни за дружеството не е намиране.
        return RegistrySnapshot(result='miss', eik=eik, source=source)

    name = ' '.join(safe_str(company.get('name')).split()) or None
    vat_registered = company.get('vat_registered')

    return RegistrySnapshot(
        result='hit',
        eik=eik or clean_eik(company.get('eik')),
        name=name,
        status=_status_of(company),
        legal_form=safe_str(company.get('legal_form'))[:64],
        vat_number=safe_str(company.get('vat_number'))[:24],
        vat_registered=bool(vat_registered) if isinstance(vat_registered, bool) else None,
        vat_status=safe_str(company.get('vat_status'))[:64],
        people=parse_people(company),
        grants=parse_funding(item.get('funding')),
        sebra=parse_sebra_observation(item.get('sebra'), eik),
        source=source,
    )


def match_quality(item: dict[str, Any]) -> tuple[str, float]:
    """Как е разпознато дружеството — име и увереност.

    Ползва се само за лог: обхождането подава ЕИК, така че съвпадението е точно.
    Ако някога се тръгне по име, ниската увереност е първото, което трябва да
    се види.
    """
    return safe_str(item.get('matched_name')), round(safe_float(item.get('match_score')), 3)


def person_company_count(record: PersonRecord | None) -> int | None:
    """Броят дружества на лицето — за колоната org_count."""
    return safe_int(record.company_count) if record is not None else None
