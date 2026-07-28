"""Разпознаване на едно и също лице от източниците.

Проблемът, който този модул решава:

    Сиела дава    „ИРИНА АЛЕКСАНДРОВА КОЛЕВА", ЕГН 1234567890, без person_id
    gestapo дава  „Ирина Александрова Колева", person_id 3217486, без ЕГН
    регистърът    „Ирина Александрова Колева", indent 9f3c…, без ЕГН

Ако записите останат разделени, лицето се раздвоява: всеки получава част от
участията, никой не стига до прага MIN_FIRMS и връзките му изчезват от мрежата.
Мостът е нормализираното име.

Правила (в този ред):
    1. ЕГН съвпада            → същото лице; ЕГН никога не се презаписва
    2. person_id съвпада      → същото лице
    3. indent съвпада         → същото лице
    4. нормализираното име съвпада с ЕДИН запис → същото лице
    5. иначе                  → ново лице

Когато правило 4 срещне два записа за едно и също име, всеки от които носи
различен идентификатор, те се сливат в един и участията се пренасят.
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from opg.db.models import Participation, Person
from opg.logging_utils import get_logger
from opg.normalize import is_valid_egn, norm_name, norm_pid, safe_str

log = get_logger(__name__)


@dataclass(slots=True)
class ResolveStats:
    """Какво се е случило при разпознаването — за лога и за отчета."""

    created: int = 0
    matched_egn: int = 0
    matched_pid: int = 0
    matched_indent: int = 0
    matched_name: int = 0
    merged: int = 0
    enriched: int = 0


class PersonResolver:
    """Намира или създава лице, сливайки данните от двата източника.

    Пази вътрешни индекси, за да не удря базата за всяко име при обхождане на
    хиляди дружества. Ползва се в рамките на една сесия.
    """

    def __init__(self, db: Session) -> None:
        self.db = db
        self.stats = ResolveStats()
        self._by_egn: dict[str, Person] = {}
        self._by_pid: dict[str, Person] = {}
        self._by_indent: dict[str, Person] = {}
        self._by_name: dict[str, list[Person]] = {}
        self._loaded = False

    # ── Индекси ──────────────────────────────────────────────────────────────
    def _load_indexes(self) -> None:
        """Зарежда наличните лица веднъж, вместо да търси при всяко обръщение."""
        if self._loaded:
            return
        for person in self.db.scalars(select(Person)):
            self._index(person)
        self._loaded = True

    def _index(self, person: Person) -> None:
        if person.egn:
            self._by_egn[person.egn] = person
        if person.gestapo_id:
            self._by_pid[person.gestapo_id] = person
        if person.registry_indent:
            self._by_indent[person.registry_indent] = person
        self._by_name.setdefault(person.norm_name, []).append(person)

    def _deindex(self, person: Person) -> None:
        if person.egn:
            self._by_egn.pop(person.egn, None)
        if person.gestapo_id:
            self._by_pid.pop(person.gestapo_id, None)
        if person.registry_indent:
            self._by_indent.pop(person.registry_indent, None)
        bucket = self._by_name.get(person.norm_name)
        if bucket and person in bucket:
            bucket.remove(person)

    # ── Разпознаване ─────────────────────────────────────────────────────────
    def resolve(
        self,
        name: str,
        egn: str | None = None,
        gestapo_id: str | None = None,
        registry_indent: str | None = None,
    ) -> Person:
        """Връща лицето, което отговаря на подадените данни."""
        self._load_indexes()

        display_name = ' '.join(safe_str(name).split())
        normalized = norm_name(display_name)
        egn = safe_str(egn) if is_valid_egn(egn) else None
        gestapo_id = norm_pid(gestapo_id) or None
        registry_indent = safe_str(registry_indent) or None

        by_egn = self._by_egn.get(egn) if egn else None
        by_pid = self._by_pid.get(gestapo_id) if gestapo_id else None
        by_indent = self._by_indent.get(registry_indent) if registry_indent else None

        person = self._match_by_identifier(by_egn, by_pid, by_indent)
        if person is None:
            person = self._match_by_name(normalized, egn, gestapo_id, registry_indent)

        if person is None:
            person = Person(
                egn=egn,
                gestapo_id=gestapo_id,
                registry_indent=registry_indent,
                name=display_name,
                norm_name=normalized,
            )
            self.db.add(person)
            self.db.flush()
            self._index(person)
            self.stats.created += 1
            return person

        self._enrich(person, display_name, egn, gestapo_id, registry_indent)
        return person

    def _match_by_identifier(
        self,
        by_egn: Person | None,
        by_pid: Person | None,
        by_indent: Person | None,
    ) -> Person | None:
        """Съпоставя по точен идентификатор и слива разминалите се записи.

        Задържа първия по реда ЕГН → person_id → indent и влива в него
        останалите. Обратното (нов запис) би раздвоило лицето точно тогава,
        когато имаме най-много данни за него.
        """
        found: list[Person] = []
        for candidate in (by_egn, by_pid, by_indent):
            # Сравнението е по идентичност, а не по равенство: два от индексите
            # често сочат един и същи обект и повторното сливане би изтрило
            # вече изтрит запис.
            if candidate is not None and all(candidate is not seen for seen in found):
                found.append(candidate)
        if not found:
            return None

        person = found[0]
        for other in found[1:]:
            person = self._merge(keep=person, drop=other)

        if by_egn is not None:
            self.stats.matched_egn += 1
        elif by_pid is not None:
            self.stats.matched_pid += 1
        else:
            self.stats.matched_indent += 1
        return person

    def _match_by_name(
        self,
        normalized: str,
        egn: str | None,
        gestapo_id: str | None,
        registry_indent: str | None = None,
    ) -> Person | None:
        """Съпоставя по нормализирано име, ако съвпадението е еднозначно."""
        candidates = list(self._by_name.get(normalized, []))
        if not candidates:
            return None

        # Не закачаме към запис, чийто идентификатор вече е различен — това са
        # двама различни души с еднакви имена и сливането им би било грешка.
        if egn:
            candidates = [p for p in candidates if not p.egn or p.egn == egn]
        if gestapo_id:
            candidates = [p for p in candidates if not p.gestapo_id or p.gestapo_id == gestapo_id]
        if registry_indent:
            candidates = [
                p for p in candidates
                if not p.registry_indent or p.registry_indent == registry_indent
            ]

        if len(candidates) != 1:
            if len(candidates) > 1:
                log.debug(
                    'Двусмислено име „%s" — %d кандидата, създава се нов запис',
                    normalized, len(candidates),
                )
            return None

        self.stats.matched_name += 1
        return candidates[0]

    def _enrich(
        self,
        person: Person,
        display_name: str,
        egn: str | None,
        gestapo_id: str | None,
        registry_indent: str | None = None,
    ) -> None:
        """Допълва липсващите полета, без да презаписва вече known данни."""
        changed = False

        # ЕГН от data.txt е водещо и не се презаписва.
        if egn and not person.egn:
            person.egn = egn
            self._by_egn[egn] = person
            changed = True
        if gestapo_id and not person.gestapo_id:
            person.gestapo_id = gestapo_id
            self._by_pid[gestapo_id] = person
            changed = True
        if registry_indent and not person.registry_indent:
            person.registry_indent = registry_indent
            self._by_indent[registry_indent] = person
            changed = True
        # Изписването с малки букви е по-четимо от версалите на Сиела.
        if display_name and any(c.islower() for c in display_name) and person.name != display_name:
            person.name = display_name
            changed = True

        if changed:
            self.stats.enriched += 1

    def _merge(self, keep: Person, drop: Person) -> Person:
        """Слива два записа за едно и също лице.

        Участията на изоставения запис се пренасят; дублиращите се (една и
        съща фирма и роля) се изхвърлят, защото ключът е уникален.

        РЕДЪТ НА ТРИТЕ FLUSH-А НЕ Е УКРАСА. Всеки от тях предотвратява по един
        мълчалив начин да се изгубят данни — вижте коментарите по-долу.
        """
        existing = {
            (p.firm_id, p.role)
            for p in self.db.scalars(
                select(Participation).where(Participation.person_id == keep.id)
            )
        }
        for participation in list(
            self.db.scalars(select(Participation).where(Participation.person_id == drop.id))
        ):
            if (participation.firm_id, participation.role) in existing:
                self.db.delete(participation)
            else:
                participation.person_id = keep.id
                existing.add((participation.firm_id, participation.role))

        # (1) Пренесените участия се записват ПРЕДИ изтриването на изоставения
        # запис. Person.participations е с cascade='all, delete-orphan', а
        # db.delete() зарежда колекцията веднага, за да я каскадира. Сесията е с
        # autoflush=False, тоест без този flush базата още вижда участията като
        # чужди и каскадата ги изтрива — лицето остава без половината си фирми.
        self.db.flush()

        # (2) Идентификаторите се пренасят ЧАК след като изоставеният запис
        # изчезне. И трите колони са уникални, а SQLAlchemy изпълнява UPDATE
        # преди DELETE в един flush: присвояването преди изтриването удря
        # ограничението за уникалност и проваля цялото обхождане.
        egn, gestapo_id, indent = drop.egn, drop.gestapo_id, drop.registry_indent

        self._deindex(drop)
        self.db.delete(drop)
        self.db.flush()

        if egn and not keep.egn:
            keep.egn = egn
        if gestapo_id and not keep.gestapo_id:
            keep.gestapo_id = gestapo_id
        if indent and not keep.registry_indent:
            keep.registry_indent = indent
        # (3) Записваме и тях, преди извикващият да продължи с други лица.
        self.db.flush()

        self._index(keep)
        self.stats.merged += 1
        log.debug('Слети два записа за „%s"', keep.name)
        return keep

    # ── Участия ──────────────────────────────────────────────────────────────
    def link(
        self,
        firm_id: int,
        person: Person,
        role: str = '',
        org_count: int | None = None,
        source: str = 'ciela',
    ) -> Participation:
        """Създава или обновява участие на лице в дружество."""
        role = safe_str(role)[:128]
        participation = self.db.scalar(
            select(Participation).where(
                Participation.firm_id == firm_id,
                Participation.person_id == person.id,
                Participation.role == role,
            )
        )
        if participation is None:
            participation = Participation(
                firm_id=firm_id,
                person_id=person.id,
                role=role,
                org_count=org_count,
                source=source,
            )
            self.db.add(participation)
        elif org_count is not None:
            participation.org_count = org_count
        return participation

    def log_stats(self) -> None:
        s = self.stats
        log.info(
            'Лица: %d нови · %d по ЕГН · %d по person_id · %d по indent · %d по име · '
            '%d слети · %d допълнени',
            s.created, s.matched_egn, s.matched_pid, s.matched_indent,
            s.matched_name, s.merged, s.enriched,
        )
