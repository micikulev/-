"""Разчитане на справки за фирмени взаимосвързаности от правния софтуер.

Поддържа .rtf (с нива на вложеност), .txt и .docx.

РАЗЛИКА СПРЯМО СТАРИЯ import_data.py
────────────────────────────────────
Старият скрипт записваше data.txt на два отделни блока — първо всички фирми,
после всички лица. Така връзката „кое лице в коя фирма" се губеше, а opg.py
после четеше файла с правилото „лицето принадлежи на последния видян ЕИК" и
приписваше всички лица на последната фирма по азбучен ред.

Тук връзката се пази при разчитането: всяко лице се закача за дружеството,
под което стои в справката, и така влиза в базата.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from opg.constants import EGN_RE, EIK_RE, STATE_EIK_PREFIX
from opg.logging_utils import get_logger
from opg.normalize import clean_firm_name, detect_status, norm_name

log = get_logger(__name__)

SUPPORTED_SUFFIXES = frozenset({'.rtf', '.txt', '.docx', '.doc'})


# ══════════════════════════════════════════════════════════════════════════════
# РЕЗУЛТАТ ОТ РАЗЧИТАНЕТО
# ══════════════════════════════════════════════════════════════════════════════
@dataclass(slots=True)
class ParsedPerson:
    """Лице, вписано в дружество."""

    egn: str
    name: str


@dataclass(slots=True)
class ParsedFirm:
    """Дружество заедно с вписаните в него лица."""

    eik: str
    name: str
    status: str
    people: dict[str, ParsedPerson] = field(default_factory=dict)


@dataclass(slots=True)
class StateTree:
    """Дружество с ЕИК 000... — община, министерство, партия или НПО.

    Не влиза автоматично в анализа: потребителят решава кои да се включат.
    Иначе една община свързва всички с всички и мрежата става безсмислена.
    """

    eik: str
    name: str
    children: list[str] = field(default_factory=list)


@dataclass(slots=True)
class ParseResult:
    """Всичко, извлечено от един файл."""

    firms: dict[str, ParsedFirm] = field(default_factory=dict)
    persons: dict[str, ParsedPerson] = field(default_factory=dict)
    state_trees: dict[str, StateTree] = field(default_factory=dict)
    skipped_lines: int = 0

    @property
    def person_count(self) -> int:
        return len(self.persons)

    @property
    def participation_count(self) -> int:
        return sum(len(f.people) for f in self.firms.values())


# ══════════════════════════════════════════════════════════════════════════════
# ИЗВЛИЧАНЕ НА ИМЕНА
# ══════════════════════════════════════════════════════════════════════════════
_ADDRESS_SEPARATORS = (', гр.', ', с.', ', общ.', ', обл.', ', ЕИК')


def extract_firm_name(line: str) -> str:
    """Чистото наименование от реда с фирма.

    Пример: „КОРИНА БГ, гр. Габрово, общ. Габрово, ЕИК: 131086308, ..."
    Спираме при първия административен разделител.
    """
    name = line.strip()
    for separator in _ADDRESS_SEPARATORS:
        index = name.find(separator)
        if index > 0:
            name = name[:index]
            break
    return clean_firm_name(name.strip().rstrip(','))


def extract_person_name(line: str) -> str:
    """Трите имена от реда с лице.

    Пример: „МИРОСЛАВ ИВАНОВ ХИНКОВ, ЕГН: 5911273040, 02.10.2004 Акционер"
    """
    name = line.strip()
    index = name.find(', ЕГН')
    if index > 0:
        name = name[:index]
    return ' '.join(name.strip().rstrip(',').split())


# ══════════════════════════════════════════════════════════════════════════════
# ЧЕТЕНЕ НА ФАЙЛОВЕТЕ
# ══════════════════════════════════════════════════════════════════════════════
def _decode_rtf_paragraph(paragraph: str) -> str:
    """Декодира един RTF параграф до четим текст с правилни интервали.

    striprtf се справя със съдържанието, но губи нивата на вложеност, а те са
    цялата информация за структурата на справката. Затова декодираме сами.
    """
    result: list[str] = []
    i = 0
    while i < len(paragraph):
        char = paragraph[i]
        if char == '\\':
            if i + 1 < len(paragraph) and paragraph[i + 1] == "'":
                # Шестнадесетичен escape \'XX → байт в cp1251
                hex_value = paragraph[i + 2:i + 4]
                # Нарочно try/except, а не contextlib.suppress: този цикъл минава
                # знак по знак през целия файл и създаването на контекстен
                # мениджър за всеки escape се усеща при по-големи справки.
                try:  # noqa: SIM105
                    result.append(bytes([int(hex_value, 16)]).decode('cp1251', errors='replace'))
                except ValueError:
                    pass
                i += 4
            else:
                # RTF команда — пропускаме я заедно с числовия ѝ аргумент
                j = i + 1
                while j < len(paragraph) and (paragraph[j].isalpha() or paragraph[j] == '-'):
                    j += 1
                while j < len(paragraph) and paragraph[j].isdigit():
                    j += 1
                if j < len(paragraph) and paragraph[j] == ' ':
                    j += 1
                i = j
        elif char in '{}':
            i += 1
        elif char == ' ':
            result.append(' ')
            i += 1
        elif 32 <= ord(char) <= 126:
            result.append(char)
            i += 1
        else:
            i += 1
    return ' '.join(''.join(result).split())


_PARD_RE = re.compile(r'\\pard\s*(.*?)(?=\\pard\s|\\sect\s|$)', re.DOTALL)
_LI_RE = re.compile(r'\\li(\d+)')
_PAR_SPLIT_RE = re.compile(r'\\par\b')


def read_rtf_with_levels(path: Path) -> list[tuple[int, str]]:
    """Чете RTF и връща двойки (ниво, текст).

    Структурата в справките е:
        \\pard\\li<N>  →  задава нивото (N // 150 = ниво)
        \\par          →  нов ред вътре в блока
        \\pard         →  нов блок с ново ниво

    Един \\pard блок може да съдържа много \\par реда с различни фирми —
    всички на едно и също ниво.
    """
    content = path.read_bytes().decode('latin-1')
    results: list[tuple[int, str]] = []

    for pard_match in _PARD_RE.finditer(content):
        block = pard_match.group(0)
        li_match = _LI_RE.search(block)
        level = (int(li_match.group(1)) if li_match else 0) // 150
        for part in _PAR_SPLIT_RE.split(block):
            text = _decode_rtf_paragraph(part)
            # Редовете без кирилица са RTF служебни остатъци.
            if len(text) > 3 and any('\u0400' <= c <= '\u04FF' for c in text):
                results.append((level, text))

    return results


def read_lines(path: Path) -> list[tuple[int, str]]:
    """Чете произволен поддържан файл до двойки (ниво, текст).

    Само RTF носи нива; за .txt и .docx всички редове са на ниво 0.
    """
    suffix = path.suffix.lower()

    if suffix == '.rtf':
        return read_rtf_with_levels(path)

    if suffix == '.docx':
        try:
            import docx
        except ImportError as exc:  # pragma: no cover
            raise ImportError(
                'За .docx е нужен пакетът python-docx: pip install python-docx'
            ) from exc
        lines = [p.text for p in docx.Document(str(path)).paragraphs]
    else:
        lines = []
        for encoding in ('utf-8', 'cp1251', 'utf-8-sig', 'latin-1'):
            try:
                lines = path.read_text(encoding=encoding).split('\n')
                break
            except (UnicodeDecodeError, LookupError):
                continue

    return [(0, line.strip()) for line in lines if line.strip()]


# ══════════════════════════════════════════════════════════════════════════════
# РАЗЧИТАНЕ
# ══════════════════════════════════════════════════════════════════════════════
def parse_entries(pairs: list[tuple[int, str]]) -> ParseResult:
    """Разчита двойките (ниво, текст) до фирми, лица и 000-дървета.

    ПРАВИЛО ЗА 000 ЕИК:
      • 000 ЕИК на ниво N отваря блок
      • всички следващи редове с ниво > N са негови деца
      • блокът свършва при ред с ниво <= N
      • децата НЕ влизат във firms — само в дървото за преглед
      • лицата (ЕГН) винаги влизат в persons

    ПРАВИЛО ЗА ПРИНАДЛЕЖНОСТ:
      Лицето се закача за най-близкото предхождащо дружество с ниво <= неговото.
      При плосък текст (всички нива са 0) това е просто последната видяна фирма,
      което съвпада с формата на справката: ред с ЕИК, следван от редовете с ЕГН.
    """
    result = ParseResult()

    # Предварителен проход: чистите наименования на 000 дружествата, когато са
    # основен запис в реда. По-късно ги ползваме, ако 000 ЕИК се появи само
    # като участие в края на друг ред.
    state_names: dict[str, str] = {}
    for _, line in pairs:
        match = EIK_RE.search(line)
        if not match:
            continue
        eik = match.group(1)
        if eik.startswith(STATE_EIK_PREFIX) and eik not in state_names:
            name = extract_firm_name(line)
            if len(name) > 3 and 'Свързани лица' not in name:
                state_names[eik] = name

    # Стекове: (ЕИК, ниво). Единият следи 000 блоковете, другият — обикновените
    # дружества, за да знаем към кое се отнася следващото лице.
    state_stack: list[tuple[str, int]] = []
    firm_stack: list[tuple[str, int]] = []

    for level, line in pairs:
        while state_stack and level <= state_stack[-1][1]:
            state_stack.pop()

        egn_match = EGN_RE.search(line)
        eik_match = EIK_RE.search(line)

        if egn_match:
            egn = egn_match.group(1)
            name = extract_person_name(line)
            # Изискваме поне две същински думи — иначе е остатък от справката.
            if len([w for w in name.split() if len(w) > 1]) < 2:
                result.skipped_lines += 1
                continue

            person = result.persons.setdefault(egn, ParsedPerson(egn=egn, name=name))

            # Лицето принадлежи на най-близкото дружество с ниво <= неговото.
            while firm_stack and firm_stack[-1][1] > level:
                firm_stack.pop()
            if firm_stack:
                firm = result.firms.get(firm_stack[-1][0])
                if firm is not None:
                    firm.people.setdefault(egn, person)

            if state_stack:
                result.state_trees[state_stack[-1][0]].children.append(line)
            continue

        if eik_match:
            # В един ред може да има повече от един ЕИК (например фирма и
            # акционер с дял в същия параграф). Първият е основният запис.
            all_eiks = EIK_RE.findall(line)
            eik = eik_match.group(1)
            name = extract_firm_name(line)
            if len(name) <= 3 or 'Свързани лица' in name:
                result.skipped_lines += 1
                continue

            if eik.startswith(STATE_EIK_PREFIX):
                result.state_trees.setdefault(eik, StateTree(eik=eik, name=name))
                state_stack.append((eik, level))
            elif state_stack:
                result.state_trees[state_stack[-1][0]].children.append(line)
            else:
                existing = result.firms.get(eik)
                status = detect_status(line)
                if existing is None:
                    result.firms[eik] = ParsedFirm(eik=eik, name=name, status=status)
                else:
                    # По-дългото наименование обикновено е по-пълното.
                    if len(name) > len(existing.name):
                        existing.name = name
                    # По-късна справка, показваща заличаване, е по-новото състояние.
                    if status != existing.status and existing.status == 'развиващ дейност':
                        existing.status = status

                while firm_stack and firm_stack[-1][1] >= level:
                    firm_stack.pop()
                firm_stack.append((eik, level))

            # Допълнителни 000 ЕИК в същия ред — само участие, не блок.
            for extra_eik in all_eiks[1:]:
                if extra_eik.startswith(STATE_EIK_PREFIX) and extra_eik not in result.state_trees:
                    result.state_trees[extra_eik] = StateTree(
                        eik=extra_eik,
                        name=state_names.get(extra_eik, extra_eik),
                    )
            continue

        if state_stack and line.strip():
            result.state_trees[state_stack[-1][0]].children.append(line)
        else:
            result.skipped_lines += 1

    return result


def parse_file(path: Path) -> ParseResult:
    """Разчита един файл от правния софтуер."""
    if path.suffix.lower() not in SUPPORTED_SUFFIXES:
        raise ValueError(
            f'Неподдържан формат: {path.suffix}. '
            f'Очаквани: {", ".join(sorted(SUPPORTED_SUFFIXES))}'
        )
    pairs = read_lines(path)
    result = parse_entries(pairs)
    log.info(
        'Разчетен %s: %d фирми, %d лица, %d участия, %d 000-дружества (пропуснати редове: %d)',
        path.name,
        len(result.firms),
        result.person_count,
        result.participation_count,
        len(result.state_trees),
        result.skipped_lines,
    )
    return result


# ══════════════════════════════════════════════════════════════════════════════
# СЪВМЕСТИМОСТ СЪС СТАРИЯ data.txt
# ══════════════════════════════════════════════════════════════════════════════
def parse_data_txt(path: Path) -> ParseResult:
    """Чете стар data.txt — за пренасяне на вече събрани проучвания.

    Форматът е: ред с ЕИК открива фирма, следващите редове с ЕГН са лицата в
    нея, докато не дойде нов ЕИК. Коментарите (# в началото) се игнорират.
    """
    lines = [
        (0, line.strip())
        for line in path.read_text(encoding='utf-8', errors='replace').splitlines()
        if line.strip() and not line.lstrip().startswith('#')
    ]
    return parse_entries(lines)


def build_name_to_egn(result: ParseResult) -> dict[str, str]:
    """Мост „нормализирано име → ЕГН".

    Ключът е нормализираното име, за да съвпада и когато gestapo го изпише
    другояче. Имена с повече от едно ЕГН се пропускат — там съвпадението е
    двусмислено и по-добре да няма ЕГН, отколкото грешно.
    """
    by_name: dict[str, set[str]] = {}
    for person in result.persons.values():
        by_name.setdefault(norm_name(person.name), set()).add(person.egn)
    return {name: next(iter(egns)) for name, egns in by_name.items() if len(egns) == 1}
