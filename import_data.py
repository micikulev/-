# -*- coding: utf-8 -*-
"""
ИМПОРТ НА ДАННИ → data.txt
══════════════════════════════════════════════════════════════════════════════
Отваря диалог за избор на файл (.rtf, .doc, .docx, .txt),
парсва всички фирми и лица, дедупликира по ЕИК/ЕГН и записва
резултата в data.txt (добавя към съществуващите данни).

ПОДДЪРЖАНИ ФОРМАТИ:
  .rtf        — Справки от БУЛСТАТ (cp1251 или utf-8)
  .txt        — Текстови файлове в същия формат
  .docx       — Word документи (python-docx)
  .doc        — Стар Word (конвертира се)

ЛОГИКА:
  1. Парсва всеки ред — разпознава фирми (ЕИК) и лица (ЕГН)
  2. Извлича: чисто наименование + ЕИК/ЕГН
  3. Дедупликира новите записи помежду им
  4. Кръстосва с вече съществуващите в data.txt
  5. Сортира: фирми по азбучен ред, после лица по азбучен ред
  6. Добавя само нови записи в data.txt (не трие съществуващите)
  7. Показва подробен отчет
══════════════════════════════════════════════════════════════════════════════
"""

import os
import re
import sys
import datetime
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

# ══════════════════════════════════════════════════════════════════════════════
# КОНФИГУРАЦИЯ
# ══════════════════════════════════════════════════════════════════════════════
BASE_DIR   = r'C:\python apps\opg filter'
DATA_FILE  = os.path.join(BASE_DIR, 'data.txt')
LOG_FILE   = os.path.join(BASE_DIR, 'import_data.log')

# ЕИК-ове започващи с 000 = държавни, общински, партии, НПО регистрирани
# в Булстат преди 2003 — обикновено не са интересни за анализа
STATE_EIK_PREFIX = '000'

# ══════════════════════════════════════════════════════════════════════════════
# LOGGING
# ══════════════════════════════════════════════════════════════════════════════
_log_fh = None

def log_init():
    global _log_fh
    _log_fh = open(LOG_FILE, 'a', encoding='utf-8')
    ts = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    _log_fh.write(f'\n{"═"*60}\n[{ts}] IMPORT SESSION\n{"═"*60}\n')

def log(msg):
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    line = f'[{ts}] {msg}'
    print(line)
    if _log_fh:
        _log_fh.write(line + '\n')
        _log_fh.flush()

def log_close():
    if _log_fh:
        _log_fh.close()

# ══════════════════════════════════════════════════════════════════════════════
# ПАРСВАНЕ НА ФАЙЛ
# ══════════════════════════════════════════════════════════════════════════════
EIK_RE = re.compile(r'ЕИК:\s*(\d{9,13})')
EGN_RE = re.compile(r'ЕГН:\s*(\d{10})')

def extract_firm_name(line):
    """Извлича чистото наименование на фирмата от реда."""
    # Пример: 'КОРИНА БГ, гр. Габрово, общ. Габрово, обл. Габрово, ЕИК: 131086308, ...'
    # Спираме при ', гр.' или ', с.' или ', ЕИК'
    # Взимаме само частта преди първата запетая с ', гр' или директно до ЕИК
    name = line.strip()
    # Махаме всичко след ', гр.' / ', с.' / ', общ.' (административен адрес)
    for sep in [', гр.', ', с.', ', общ.', ', обл.', ', ЕИК']:
        idx = name.find(sep)
        if idx > 0:
            name = name[:idx]
            break
    # Махаме trailing запетаи и интервали
    name = name.strip().rstrip(',').strip()
    return name

def extract_person_name(line):
    """Извлича чистото три-именно от реда с лице."""
    # Пример: 'МИРОСЛАВ ИВАНОВ ХИНКОВ, ЕГН: 5911273040, 02.10.2004 Акционер...'
    name = line.strip()
    # Спираме при ', ЕГН'
    idx = name.find(', ЕГН')
    if idx > 0:
        name = name[:idx]
    name = name.strip().rstrip(',').strip()
    return name

def _decode_rtf_para(para):
    """Декодира един RTF параграф до четим текст с правилни интервали."""
    result = []
    i = 0
    while i < len(para):
        if para[i] == '\\':
            if i+1 < len(para) and para[i+1] == "'":
                # Hex escape \'XX → cp1251 байт
                hex_val = para[i+2:i+4]
                try:
                    byte = bytes([int(hex_val, 16)])
                    result.append(byte.decode('cp1251', errors='replace'))
                except Exception:
                    pass
                i += 4
            else:
                # RTF команда — пропускаме
                j = i + 1
                while j < len(para) and (para[j].isalpha() or para[j] == '-'):
                    j += 1
                while j < len(para) and (para[j].isdigit()):
                    j += 1
                if j < len(para) and para[j] == ' ':
                    j += 1
                i = j
        elif para[i] in ('{', '}'):
            i += 1
        elif para[i] == ' ':
            result.append(' ')
            i += 1
        elif 32 <= ord(para[i]) <= 126:
            result.append(para[i])
            i += 1
        else:
            i += 1
    return ' '.join(''.join(result).split())


def read_rtf_with_levels(filepath):
    """
    Чете RTF файл и връща списък от (ниво, текст) двойки.

    Структура на RTF-а от БУЛСТАТ:
      \\pard\\li<N>  →  задава нивото (N//150 = ниво)
      \\par          →  нов ред вътре в блока (всяка фирма/лице)
      \\pard         →  нов блок с ново ниво

    Един \\pard блок може да съдържа множество \\par реда
    с различни фирми — всички на едно и също ниво.
    """
    with open(filepath, 'rb') as f:
        raw = f.read()
    content = raw.decode('latin-1')

    results = []
    pard_re = re.compile(r'\\pard\s*(.*?)(?=\\pard\s|\\sect\s|$)', re.DOTALL)

    for pard_m in pard_re.finditer(content):
        pard_block = pard_m.group(0)
        li_m = re.search(r'\\li(\d+)', pard_block)
        indent = int(li_m.group(1)) if li_m else 0
        level  = indent // 150
        for part in re.split(r'\\par\b', pard_block):
            text = _decode_rtf_para(part)
            if len(text) > 3 and any('\u0400' <= c <= '\u04FF' for c in text):
                results.append((level, text))

    return results


def read_text_content(filepath):
    """
    Чете файл и връща списък от редове (без нивова информация).
    Ползва се за .txt и .docx; за .rtf използваме read_rtf_with_levels.
    """
    ext = os.path.splitext(filepath)[1].lower()

    if ext == '.rtf':
        # За RTF ползваме нивовото четене
        pairs = read_rtf_with_levels(filepath)
        return [text for _, text in pairs]

    if ext in ('.docx',):
        try:
            import docx
        except ImportError:
            raise ImportError('Нужен е пакетът python-docx: pip install python-docx')
        doc = docx.Document(filepath)
        lines = [p.text for p in doc.paragraphs]

    else:  # .txt, .doc
        lines = []
        for enc in ['utf-8', 'cp1251', 'utf-8-sig', 'latin-1']:
            try:
                with open(filepath, 'r', encoding=enc, errors='strict') as f:
                    lines = f.read().split('\n')
                break
            except (UnicodeDecodeError, Exception):
                continue

    return [l.strip() for l in lines if l.strip()]


def parse_entries(lines_or_pairs, is_rtf=False):
    """
    Парсва редове и връща firms, persons, state_trees.

    ПРАВИЛО ЗА 000 ЕИК (само за RTF с нива):
      - 000 ЕИК на ниво N отваря блок
      - Всички следващи редове с ниво > N са негови деца (children)
      - Блокът свършва при ред с ниво <= N
      - Децата НЕ влизат в firms — само в children на дървото
      - Лицата (ЕГН) винаги влизат в persons

    За не-RTF: всички редове се третират плоско (ниво=0).
    """
    firms       = {}
    persons     = {}
    state_trees = {}
    skipped     = 0

    if is_rtf:
        pairs = lines_or_pairs
    else:
        pairs = [(0, line) for line in lines_or_pairs]

    # Предварителен проход — събираме имената на всички 000 ЕИК
    # когато са основен запис в реда (първи ЕИК)
    state_names = {}
    for _, line in pairs:
        eik_m = EIK_RE.search(line)
        if not eik_m:
            continue
        eik = eik_m.group(1)
        if eik.startswith(STATE_EIK_PREFIX) and eik not in state_names:
            name = extract_firm_name(line)
            if len(name) > 3 and 'Свързани лица' not in name:
                state_names[eik] = name

    # Основен проход
    # Стек: [(eik, ниво)] — поддържа вложени 000 блокове
    state_stack = []

    for level, line in pairs:
        # Затваряме блокове чието ниво >= текущото (излезли сме от тях)
        while state_stack and level <= state_stack[-1][1]:
            state_stack.pop()

        egn_m = EGN_RE.search(line)
        eik_m = EIK_RE.search(line)

        if egn_m:
            egn  = egn_m.group(1)
            name = extract_person_name(line)
            words = [w for w in name.split() if len(w) > 1]
            if len(words) >= 2 and egn not in persons:
                persons[egn] = {'name': name, 'egn': egn}
            if state_stack:
                state_trees[state_stack[-1][0]]['children'].append(line)

        elif eik_m:
            # Търсим ВСИЧКИ ЕИК в реда — може да има повече от един
            # (напр. фирма + акционер с дял в същия параграф)
            all_eiks = EIK_RE.findall(line)
            eik  = eik_m.group(1)          # първият ЕИК = основен запис
            name = extract_firm_name(line)
            if len(name) <= 3 or 'Свързани лица' in name:
                skipped += 1
                continue

            # Обработваме основния ЕИК
            if eik.startswith(STATE_EIK_PREFIX):
                if eik not in state_trees:
                    state_trees[eik] = {'name': name, 'eik': eik, 'children': []}
                state_stack.append((eik, level))
            elif state_stack:
                state_trees[state_stack[-1][0]]['children'].append(line)
            else:
                if eik not in firms:
                    firms[eik] = {'name': name, 'eik': eik}

            # Проверяваме дали има допълнителни 000 ЕИК в реда
            # (напр. акционер с 000 ЕИК посочен като дял в края)
            for extra_eik in all_eiks[1:]:
                if extra_eik.startswith(STATE_EIK_PREFIX) and extra_eik not in state_trees:
                    # Използваме предварително събраното чисто наименование
                    extra_name = state_names.get(extra_eik, extra_eik)
                    state_trees[extra_eik] = {
                        'name':     extra_name,
                        'eik':      extra_eik,
                        'children': [],
                    }
                    # Не правим push — само участие, не структурен блок
        else:
            if state_stack and line.strip():
                state_trees[state_stack[-1][0]]['children'].append(line)
            else:
                skipped += 1

    return firms, persons, state_trees, skipped


def load_existing_data():
    """Зарежда вече съществуващите записи от data.txt."""
    existing_eiks = {}
    existing_egns = {}

    if not os.path.exists(DATA_FILE):
        return existing_eiks, existing_egns

    with open(DATA_FILE, 'r', encoding='utf-8', errors='replace') as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith('#'):
                continue
            egn_m = EGN_RE.search(line)
            eik_m = EIK_RE.search(line)
            if egn_m:
                existing_egns[egn_m.group(1)] = line
            elif eik_m:
                existing_eiks[eik_m.group(1)] = line

    return existing_eiks, existing_egns


def write_data_file(existing_eiks, existing_egns,
                    new_firms, new_persons):
    """
    Записва обединените данни в data.txt.
    Формат:
      ФИРМА АД, гр. София, ЕИК 123456789
      ИМЕ ПРЕЗИМЕ ФАМИЛИЯ, ЕГН 0000000000
    Сортирано: фирми по азбучен ред, после лица по азбучен ред.
    """
    # Обединяваме стари + нови
    all_firms   = {**existing_eiks}
    all_persons = {**existing_egns}

    added_f = added_p = 0
    for eik, data in new_firms.items():
        if eik not in all_firms:
            all_firms[eik] = f'{data["name"]}, ЕИК {eik}'
            added_f += 1

    for egn, data in new_persons.items():
        if egn not in all_persons:
            all_persons[egn] = f'{data["name"]}, ЕГН {egn}'
            added_p += 1

    # Сортираме по наименование (case-insensitive, кирилица)
    sorted_firms   = sorted(all_firms.values(),
                            key=lambda x: x.upper())
    sorted_persons = sorted(all_persons.values(),
                            key=lambda x: x.upper())

    ts = datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    with open(DATA_FILE, 'w', encoding='utf-8') as f:
        f.write(f'# data.txt — обновен на {ts}\n')
        f.write(f'# Фирми: {len(sorted_firms)} | Лица: {len(sorted_persons)}\n\n')
        f.write('# ── ФИРМИ ──────────────────────────────────────────\n')
        for line in sorted_firms:
            f.write(line + '\n')
        f.write('\n# ── ЛИЦА ───────────────────────────────────────────\n')
        for line in sorted_persons:
            f.write(line + '\n')

    return added_f, added_p, len(sorted_firms), len(sorted_persons)


# ══════════════════════════════════════════════════════════════════════════════
# GUI
# ══════════════════════════════════════════════════════════════════════════════
class StateTreeDialog(tk.Toplevel):
    """
    Диалогов прозорец за преглед на дружества с ЕИК 000...
    Показва дървото им и пита дали да се включат в импорта.
    """
    def __init__(self, parent, state_trees):
        super().__init__(parent)
        self.title('Открити държавни / общински дружества')
        self.configure(bg='#0d1117')
        self.geometry('820x600')
        self.resizable(True, True)
        self.transient(parent)
        self.grab_set()

        self.state_trees = state_trees
        # {eik: True/False} — дали потребителят иска да включи
        self.include = {eik: tk.BooleanVar(value=False)
                        for eik in state_trees}
        self.result_include = {}   # попълва се при OK

        self._build()

    def _build(self):
        C = {
            'bg':'#0d1117','surface':'#161b22','border':'#30363d',
            'text':'#e6edf3','muted':'#8b949e','yellow':'#d29922',
            'green':'#3fb950','red':'#f85149','blue':'#1f6feb',
        }

        # Заглавие
        tk.Frame(self, bg='#d29922', height=3).pack(fill='x')
        hdr = tk.Frame(self, bg=C['bg'], pady=10)
        hdr.pack(fill='x', padx=14)
        tk.Label(hdr,
                 text=f'⚠  Открити {len(self.state_trees)} дружества с ЕИК 000...',
                 font=('Segoe UI', 13, 'bold'),
                 bg=C['bg'], fg='#d29922').pack(side='left')

        tk.Label(self,
                 text='  Тези дружества са държавни, общински, партии или НПО регистрирани\n'
                      '  преди 2003 г. Отметнете тези, които искате да включите в data.txt.',
                 font=('Segoe UI', 9), bg=C['bg'], fg=C['muted'],
                 justify='left').pack(anchor='w', padx=14)

        tk.Frame(self, bg=C['border'], height=1).pack(fill='x', pady=(6,0))

        # Бутони Избери всички / Откажи всички
        btn_row = tk.Frame(self, bg=C['bg'], pady=4)
        btn_row.pack(fill='x', padx=14)
        tk.Button(btn_row, text='☑ Избери всички',
                  font=('Segoe UI', 8), bg=C['surface'], fg=C['muted'],
                  bd=0, padx=10, pady=4, cursor='hand2', relief='flat',
                  command=lambda: [v.set(True) for v in self.include.values()]
                  ).pack(side='left', padx=(0,6))
        tk.Button(btn_row, text='☐ Откажи всички',
                  font=('Segoe UI', 8), bg=C['surface'], fg=C['muted'],
                  bd=0, padx=10, pady=4, cursor='hand2', relief='flat',
                  command=lambda: [v.set(False) for v in self.include.values()]
                  ).pack(side='left')

        # Скролируем списък
        frame = tk.Frame(self, bg=C['bg'])
        frame.pack(fill='both', expand=True, padx=10, pady=4)

        canvas = tk.Canvas(frame, bg=C['bg'], highlightthickness=0)
        scrollbar = tk.Scrollbar(frame, orient='vertical',
                                  command=canvas.yview)
        self._scroll_frame = tk.Frame(canvas, bg=C['bg'])

        self._scroll_frame.bind('<Configure>',
            lambda e: canvas.configure(
                scrollregion=canvas.bbox('all')))

        canvas.create_window((0,0), window=self._scroll_frame, anchor='nw')
        canvas.configure(yscrollcommand=scrollbar.set)

        canvas.pack(side='left', fill='both', expand=True)
        scrollbar.pack(side='right', fill='y')

        # Mousewheel scroll
        canvas.bind_all('<MouseWheel>',
            lambda e: canvas.yview_scroll(-1*(e.delta//120), 'units'))

        # Попълваме дървото
        for eik, tree in self.state_trees.items():
            self._add_tree_entry(self._scroll_frame, eik, tree, C)

        # Долни бутони
        tk.Frame(self, bg=C['border'], height=1).pack(fill='x')
        bottom = tk.Frame(self, bg=C['bg'], pady=8)
        bottom.pack(fill='x', padx=14)

        tk.Button(bottom,
                  text='✔  Продължи с избраните',
                  font=('Segoe UI', 10, 'bold'),
                  bg=C['green'], fg='#fff',
                  bd=0, pady=10, padx=20,
                  cursor='hand2', relief='flat',
                  command=self._on_ok
                  ).pack(side='left', padx=(0,8))

        tk.Button(bottom,
                  text='✕  Пропусни всички',
                  font=('Segoe UI', 9),
                  bg=C['surface'], fg=C['muted'],
                  bd=0, pady=10, padx=14,
                  cursor='hand2', relief='flat',
                  command=self._on_skip
                  ).pack(side='left')

    def _add_tree_entry(self, parent, eik, tree, C):
        """Добавя един 000 запис с дървото му."""
        card = tk.Frame(parent, bg='#1a1400',
                        relief='flat', bd=0,
                        highlightbackground='#5c4a00',
                        highlightthickness=1)
        card.pack(fill='x', padx=6, pady=4)

        # Заглавен ред с checkbox
        hdr = tk.Frame(card, bg='#1a1400', pady=6)
        hdr.pack(fill='x', padx=8)

        cb = tk.Checkbutton(
            hdr,
            variable=self.include[eik],
            bg='#1a1400',
            activebackground='#1a1400',
            selectcolor='#30363d',
            cursor='hand2',
        )
        cb.pack(side='left')

        tk.Label(hdr,
                 text=f'🏛  {tree["name"]}',
                 font=('Segoe UI', 10, 'bold'),
                 bg='#1a1400', fg='#d29922').pack(side='left', padx=4)

        tk.Label(hdr,
                 text=f'ЕИК {eik}',
                 font=('Segoe UI', 9),
                 bg='#1a1400', fg='#8b949e').pack(side='left', padx=8)

        # Поддружества
        if tree['children']:
            children_f = tk.Frame(card, bg='#0d1117', pady=4)
            children_f.pack(fill='x', padx=16, pady=(0,6))
            shown = tree['children'][:8]
            for child in shown:
                child_clean = child.strip()[:90]
                has_egn = ',' in child_clean and 'ЕГН' in child_clean
                icon = '👤' if has_egn else '🏢'
                tk.Label(children_f,
                         text=f'  {icon}  {child_clean}',
                         font=('Consolas', 8),
                         bg='#0d1117', fg='#8b949e',
                         anchor='w', justify='left').pack(fill='x', pady=1)
            if len(tree['children']) > 8:
                tk.Label(children_f,
                         text=f'  ... и още {len(tree["children"])-8} записа',
                         font=('Consolas', 8, 'italic'),
                         bg='#0d1117', fg='#5c6370').pack(anchor='w')

    def _on_ok(self):
        self.result_include = {eik: var.get()
                                for eik, var in self.include.items()}
        self.destroy()

    def _on_skip(self):
        self.result_include = {eik: False for eik in self.include}
        self.destroy()


# ══════════════════════════════════════════════════════════════════════════════
# ГЛАВЕН ПРОЗОРЕЦ
# ══════════════════════════════════════════════════════════════════════════════
class ImportApp(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title('Импорт на данни → data.txt')
        self.configure(bg='#0d1117')
        self.geometry('720x540')
        self.resizable(True, True)

        self._build_ui()
        self.after(200, self._select_file_on_start)

    def _build_ui(self):
        C = {
            'bg':      '#0d1117',
            'surface': '#161b22',
            'border':  '#30363d',
            'text':    '#e6edf3',
            'muted':   '#8b949e',
            'accent':  '#c9372c',
            'green':   '#3fb950',
            'yellow':  '#d29922',
            'blue':    '#1f6feb',
        }
        self.C = C

        # Заглавие
        hdr = tk.Frame(self, bg=C['accent'], height=3)
        hdr.pack(fill='x')

        title_f = tk.Frame(self, bg=C['bg'], pady=12)
        title_f.pack(fill='x', padx=16)
        tk.Label(title_f, text='ИМПОРТ НА ДАННИ',
                 font=('Segoe UI', 16, 'bold'),
                 bg=C['bg'], fg='#fff').pack(side='left')
        tk.Label(title_f, text='→ data.txt',
                 font=('Segoe UI', 11),
                 bg=C['bg'], fg=C['muted']).pack(side='left', padx=(10,0), pady=(4,0))

        tk.Frame(self, bg=C['border'], height=1).pack(fill='x')

        # Файл избор
        file_f = tk.Frame(self, bg=C['surface'], pady=10)
        file_f.pack(fill='x', padx=12, pady=(10,0))

        tk.Label(file_f, text='Избран файл:',
                 font=('Segoe UI', 9), bg=C['surface'], fg=C['muted']).pack(side='left', padx=8)

        self._file_var = tk.StringVar(value='— не е избран файл —')
        tk.Label(file_f, textvariable=self._file_var,
                 font=('Segoe UI', 9, 'bold'),
                 bg=C['surface'], fg=C['text'],
                 wraplength=440, justify='left').pack(side='left', padx=4)

        btn_f = tk.Button(file_f, text='📂 Избери файл',
                          font=('Segoe UI', 9, 'bold'),
                          bg=C['blue'], fg='#fff',
                          bd=0, pady=6, padx=12,
                          cursor='hand2', relief='flat',
                          command=self._select_file)
        btn_f.pack(side='right', padx=8)

        # Статистики
        stats_f = tk.Frame(self, bg=C['bg'], pady=6)
        stats_f.pack(fill='x', padx=12)

        self._stats_labels = {}
        stats_cols = [
            ('total_f',   'Фирми в файла:',    C['blue']),
            ('total_p',   'Лица в файла:',      C['blue']),
            ('new_f',     'Нови фирми:',        C['green']),
            ('new_p',     'Нови лица:',         C['green']),
            ('dup_f',     'Дублирани фирми:',   C['muted']),
            ('dup_p',     'Дублирани лица:',    C['muted']),
        ]
        for i, (key, label, color) in enumerate(stats_cols):
            col_f = tk.Frame(stats_f, bg=C['surface'],
                             relief='flat', bd=0, padx=12, pady=8)
            col_f.grid(row=0, column=i, padx=4, pady=4, sticky='nsew')
            stats_f.columnconfigure(i, weight=1)
            tk.Label(col_f, text=label,
                     font=('Segoe UI', 8), bg=C['surface'],
                     fg=C['muted']).pack()
            lbl = tk.Label(col_f, text='—',
                           font=('Segoe UI', 18, 'bold'),
                           bg=C['surface'], fg=color)
            lbl.pack()
            self._stats_labels[key] = lbl

        # Лог
        tk.Frame(self, bg=C['border'], height=1).pack(fill='x', pady=(6,0))
        tk.Label(self, text='  📋 Лог', font=('Segoe UI', 9, 'bold'),
                 bg=C['surface'], fg=C['text'],
                 anchor='w').pack(fill='x')

        from tkinter import scrolledtext
        self._log_widget = scrolledtext.ScrolledText(
            self, font=('Consolas', 8),
            bg='#0a0e14', fg=C['text'],
            bd=0, padx=8, pady=6,
            wrap='word', state='normal', height=14,
        )
        self._log_widget.pack(fill='both', expand=True)
        self._log_widget.tag_config('ok',   foreground=C['green'])
        self._log_widget.tag_config('warn', foreground=C['yellow'])
        self._log_widget.tag_config('err',  foreground='#f85149')
        self._log_widget.tag_config('info', foreground=C['muted'])
        self._log_widget.tag_config('head', foreground=C['blue'],
                                    font=('Consolas', 8, 'bold'))
        # Позволяваме маркиране и Ctrl+C, блокираме писането
        def _block_typing(e):
            # Пропускаме Ctrl+C, Ctrl+A, стрелки, Home, End
            if e.state & 0x4:   # Ctrl е натиснат
                return          # позволяваме Ctrl+C, Ctrl+A и т.н.
            if e.keysym in ('Left','Right','Up','Down','Home','End',
                            'Prior','Next','Return','Escape'):
                return
            return 'break'      # блокираме всичко друго
        self._log_widget.bind('<Key>', _block_typing)

        # Долни бутони
        btn_row = tk.Frame(self, bg=C['bg'], pady=8)
        btn_row.pack(fill='x', padx=12)

        self._import_btn = tk.Button(
            btn_row, text='✔  Импортирай в data.txt',
            font=('Segoe UI', 10, 'bold'),
            bg=C['green'], fg='#fff',
            bd=0, pady=10, padx=20,
            cursor='hand2', relief='flat',
            state='disabled',
            command=self._do_import,
        )
        self._import_btn.pack(side='left', padx=(0,8))

        tk.Button(
            btn_row, text='✕  Затвори',
            font=('Segoe UI', 9),
            bg=C['surface'], fg=C['muted'],
            bd=0, pady=10, padx=16,
            cursor='hand2', relief='flat',
            command=self.destroy,
        ).pack(side='right')

        # Данни
        self._filepath   = None
        self._new_firms  = {}
        self._new_persons = {}
        self._exist_eiks = {}
        self._exist_egns = {}

    def _wlog(self, msg, tag='info'):
        ts = datetime.datetime.now().strftime('%H:%M:%S')
        self._log_widget.insert('end', f'[{ts}] {msg}\n', tag)
        self._log_widget.see('end')

    def _select_file_on_start(self):
        self._select_file()

    def _select_file(self):
        path = filedialog.askopenfilename(
            title='Избери файл за импорт',
            filetypes=[
                ('Поддържани файлове', '*.rtf *.txt *.docx *.doc'),
                ('RTF файлове',        '*.rtf'),
                ('Текстови файлове',   '*.txt'),
                ('Word документи',     '*.docx *.doc'),
                ('Всички файлове',     '*.*'),
            ],
            initialdir=BASE_DIR if os.path.exists(BASE_DIR) else os.path.expanduser('~'),
        )
        if not path:
            return

        self._filepath = path
        short = os.path.basename(path)
        self._file_var.set(short)
        self._wlog(f'Зареден: {path}', 'head')
        self._analyze_file(path)

    def _analyze_file(self, path):
        """Анализира файла и показва статистики без да записва."""
        self._import_btn.config(state='disabled')

        try:
            self._wlog('Четене на файла...', 'info')
            self.update()
            ext = os.path.splitext(path)[1].lower()
            is_rtf = (ext == '.rtf')

            if is_rtf:
                pairs = read_rtf_with_levels(path)
                self._wlog(f'  {len(pairs):,} параграфа прочетени (RTF с нива)', 'info')
                data_in = pairs
            else:
                lines = read_text_content(path)
                self._wlog(f'  {len(lines):,} реда прочетени', 'info')
                data_in = lines

            self._wlog('Парсване...', 'info')
            self.update()
            firms, persons, state_trees, skipped = parse_entries(data_in, is_rtf=is_rtf)
            self._wlog(f'  Намерени фирми        : {len(firms):,}', 'info')
            self._wlog(f'  Намерени лица         : {len(persons):,}', 'info')
            if state_trees:
                self._wlog(
                    f'  Държавни/000 ЕИК      : {len(state_trees):,} '
                    f'(ще бъдат прегледани)', 'warn')
            self._wlog(f'  Пропуснати редове     : {skipped:,}', 'info')

            self._wlog('Зареждане на data.txt...', 'info')
            self.update()
            exist_eiks, exist_egns = load_existing_data()
            self._wlog(f'  Съществуващи фирми   : {len(exist_eiks):,}', 'info')
            self._wlog(f'  Съществуващи лица    : {len(exist_egns):,}', 'info')

            # Показваме диалог за 000 ЕИК ако има такива
            approved_state = {}   # eik → data (само одобрените от потребителя)
            if state_trees:
                self._wlog(
                    f'  Отваряне на диалог за {len(state_trees)} '
                    f'държавни дружества...', 'warn')
                self.update()
                dlg = StateTreeDialog(self, state_trees)
                self.wait_window(dlg)

                for eik, include in dlg.result_include.items():
                    if include:
                        approved_state[eik] = state_trees[eik]
                        self._wlog(
                            f'  ✔ Включено: {state_trees[eik]["name"]} '
                            f'(ЕИК {eik})', 'ok')
                    else:
                        self._wlog(
                            f'  ✖ Пропуснато: {state_trees[eik]["name"]} '
                            f'(ЕИК {eik})', 'info')

                # Добавяме одобрените към firms
                for eik, data in approved_state.items():
                    if eik not in firms:
                        firms[eik] = data

            # Изчисляваме нови vs дублирани
            new_firms   = {k:v for k,v in firms.items()   if k not in exist_eiks}
            new_persons = {k:v for k,v in persons.items() if k not in exist_egns}
            dup_firms   = len(firms)   - len(new_firms)
            dup_persons = len(persons) - len(new_persons)

            self._wlog(f'  Нови фирми         : {len(new_firms):,}', 'ok')
            self._wlog(f'  Нови лица          : {len(new_persons):,}', 'ok')
            self._wlog(f'  Дублирани фирми    : {dup_firms:,} (ще се пропуснат)', 'warn')
            self._wlog(f'  Дублирани лица     : {dup_persons:,} (ще се пропуснат)', 'warn')

            # Обновяваме статистическите карти
            self._stats_labels['total_f'].config(text=str(len(firms)))
            self._stats_labels['total_p'].config(text=str(len(persons)))
            self._stats_labels['new_f'].config(text=str(len(new_firms)))
            self._stats_labels['new_p'].config(text=str(len(new_persons)))
            self._stats_labels['dup_f'].config(text=str(dup_firms))
            self._stats_labels['dup_p'].config(text=str(dup_persons))

            self._new_firms   = new_firms
            self._new_persons = new_persons
            self._exist_eiks  = exist_eiks
            self._exist_egns  = exist_egns

            if len(new_firms) + len(new_persons) > 0:
                self._import_btn.config(state='normal')
                self._wlog(
                    f'Готово за импорт: {len(new_firms)} нови фирми + '
                    f'{len(new_persons)} нови лица', 'ok')
            else:
                self._wlog('Няма нови записи за добавяне.', 'warn')

        except Exception as e:
            self._wlog(f'Грешка: {e}', 'err')
            import traceback
            self._wlog(traceback.format_exc(), 'err')
            messagebox.showerror('Грешка при четене', str(e))

    def _do_import(self):
        """Записва новите записи в data.txt."""
        if not self._new_firms and not self._new_persons:
            messagebox.showinfo('Импорт', 'Няма нови записи за добавяне.')
            return

        # Потвърждение
        msg = (
            f'Ще бъдат добавени:\n\n'
            f'  • {len(self._new_firms):,} нови фирми\n'
            f'  • {len(self._new_persons):,} нови лица\n\n'
            f'Файл: {DATA_FILE}\n\n'
            f'Продължи?'
        )
        if not messagebox.askyesno('Потвърждение', msg, icon='question'):
            return

        try:
            self._wlog('Записване в data.txt...', 'info')
            self.update()

            added_f, added_p, total_f, total_p = write_data_file(
                self._exist_eiks, self._exist_egns,
                self._new_firms,  self._new_persons,
            )

            self._wlog(f'  ✔ Добавени фирми : {added_f:,}', 'ok')
            self._wlog(f'  ✔ Добавени лица  : {added_p:,}', 'ok')
            self._wlog(f'  ✔ Общо фирми     : {total_f:,}', 'ok')
            self._wlog(f'  ✔ Общо лица      : {total_p:,}', 'ok')
            self._wlog(f'  ✔ Записано в: {DATA_FILE}', 'ok')

            log(f'Импорт от {self._filepath}: +{added_f} фирми, +{added_p} лица')

            messagebox.showinfo(
                'Импортът е готов ✔',
                f'Успешно добавени:\n\n'
                f'  • {added_f:,} нови фирми\n'
                f'  • {added_p:,} нови лица\n\n'
                f'Общо в data.txt:\n'
                f'  • {total_f:,} фирми\n'
                f'  • {total_p:,} лица'
            )

            # Нулираме за следващ импорт
            self._import_btn.config(state='disabled')
            self._new_firms   = {}
            self._new_persons = {}

        except Exception as e:
            self._wlog(f'Грешка при запис: {e}', 'err')
            messagebox.showerror('Грешка при запис', str(e))


# ══════════════════════════════════════════════════════════════════════════════
# СТАРТИРАНЕ
# ══════════════════════════════════════════════════════════════════════════════
if __name__ == '__main__':
    log_init()
    log('import_data.py стартиран')
    try:
        app = ImportApp()
        app.mainloop()
    finally:
        log_close()