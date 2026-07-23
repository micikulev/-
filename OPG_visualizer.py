# -*- coding: utf-8 -*-
"""
GEPHI ЕКСПОРТ – ОПГ МРЕЖОВ АНАЛИЗ
══════════════════════════════════════════════════════════════════════════════
Чете opg.data.NAP.xlsx и opg.data.SIGMA.xlsx, изгражда профил на всеки
участник и генерира два CSV файла за Gephi:

  GEPHI_nodes.csv   – един ред на човек (само ≥ MIN_FIRMS участия)
  GEPHI_edges.csv   – ръбове между двама с ≥ MIN_SHARED общи фирми
  persons_report.xlsx – пълен агрегиран профил на всеки участник

ТИП НА ВРЪЗКАТА (Тип_връзка):
  Финансова   – всички общи фирми имат НАП дълг ИЛИ обществени поръчки
  Структурна  – общите фирми са чисти (нито дълг, нито поръчки)
  Смесена     – едни имат финансово значение, други не

ГРУПИ НА ХОРАТА (Group):
  Организатор – ≥ 20 фирми
  Ключов      – ≥ 10 фирми
  Активен     – ≥ 5 фирми
  Участник    – ≥ 3 фирми (минималният праг)
══════════════════════════════════════════════════════════════════════════════
"""

import os, json, datetime
import pandas as pd
from itertools import combinations
from collections import defaultdict, Counter
from openpyxl import load_workbook
from openpyxl.styles import PatternFill, Font, Alignment
from openpyxl.utils import get_column_letter

# ══════════════════════════════════════════════════════════════════════════════
# КОНФИГУРАЦИЯ
# ══════════════════════════════════════════════════════════════════════════════
BASE_DIR    = r'C:\python apps\opg filter'
OPG_FILE    = os.path.join(BASE_DIR, 'opg.data.xlsx')      # ← грантови данни
NAP_FILE    = os.path.join(BASE_DIR, 'opg.data.NAP.xlsx')
SIGMA_FILE  = os.path.join(BASE_DIR, 'opg.data.SIGMA.xlsx')
NODES_OUT   = os.path.join(BASE_DIR, 'GEPHI_nodes.csv')
EDGES_OUT   = os.path.join(BASE_DIR, 'GEPHI_edges.csv')
REPORT_OUT  = os.path.join(BASE_DIR, 'persons_report.xlsx')
TOTALS_OUT  = os.path.join(BASE_DIR, 'GEPHI_totals.json')
LOG_FILE    = os.path.join(BASE_DIR, 'gephi_export.log')

MIN_FIRMS       = 3   # минимален брой фирми за ядрото
MIN_SHARED      = 2   # минимален брой ОБЩИ фирми за ръб
MAX_PEOPLE      = 30  # колони участници в Excel-а

# Неотменимо фиксиран курс BGN→EUR (Регламент (ЕС) 2025/1409).
# Ползва се САМО като резервен вариант, ако НАП не е дала сума в евро.
BGN_EUR_RATE    = 1.95583

GROUP_ORGANIZER = 20
GROUP_KEY       = 10
GROUP_ACTIVE    = 5

# ── Грантови колони от opg.data.xlsx ─────────────────────────────────────────
# Европейско финансиране = само Еврофондове
EU_COL          = 'Еврофондове (€)'

# Грантове = всичко без Еврофондове И без ДФЗ (ДФЗ е отделна категория)
GRANT_COLS = [
    'Еразъм+ (€)',
    'Норвежи мех. (€)',
    'Тръст соц. алт. (€)',
    'Активни граждани (€)',
    'Фонд. Лале (€)',
    'Америка за България (€)',
    'Covid-19 фонд (€)',
    'Чарлз Мот (€)',
]

# ══════════════════════════════════════════════════════════════════════════════
# LOGGING
# ══════════════════════════════════════════════════════════════════════════════
RESET="\033[0m"; BOLD="\033[1m"; RED="\033[91m"; GREEN="\033[92m"
YELLOW="\033[93m"; CYAN="\033[96m"; GREY="\033[90m"

_log_fh = open(LOG_FILE, 'a', encoding='utf-8')

def log(msg, color=RESET):
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    print(f'{GREY}[{ts}]{RESET} {color}{msg}{RESET}')
    _log_fh.write(f'[{ts}] {msg}\n')
    _log_fh.flush()

def log_section(t):
    s='═'*65; log(s,CYAN); log(f'  {t}',CYAN+BOLD); log(s,CYAN)

# ══════════════════════════════════════════════════════════════════════════════
# ПОМОЩНИ ФУНКЦИИ
# ══════════════════════════════════════════════════════════════════════════════
def safe_str(v):
    s = str(v or '').strip()
    return '' if s in ('nan','None','') else s

def safe_float(v):
    try:
        f = float(v)
        return 0.0 if pd.isna(f) else f
    except (TypeError, ValueError):
        return 0.0

def is_inactive(status):
    s = status.lower()
    return any(k in s for k in ['заличен','несъстоят','ликвидац','прекратен','неактивен'])

def person_group(n):
    if n >= GROUP_ORGANIZER: return 'Организатор'
    if n >= GROUP_KEY:       return 'Ключов'
    if n >= GROUP_ACTIVE:    return 'Активен'
    return 'Участник'

def edge_type(n_fin, n_total):
    if n_total == 0 or n_fin == 0:  return 'Структурна'
    if n_fin == n_total:             return 'Финансова'
    return 'Смесена'

def norm_name(n):
    """Нормализира към ГЛАВНИ БУКВИ + без излишни интервали."""
    return ' '.join(str(n).upper().split())

def norm_pid(pid):
    """Нормализира person_id: '3217486.0' → '3217486'"""
    if pid and '.' in pid:
        return pid.split('.')[0]
    return pid

# ══════════════════════════════════════════════════════════════════════════════
# ЗАРЕЖДАНЕ
# ══════════════════════════════════════════════════════════════════════════════
log_section('GEPHI ЕКСПОРТ – СТАРТ')
log(f'Старт: {datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}', BOLD)

log(f'Зареждане на NAP файла...', YELLOW)
df_nap = pd.read_excel(NAP_FILE, dtype={'ЕИК': str})
df_nap['ЕИК'] = df_nap['ЕИК'].astype(str).str.strip().str.replace(r'\.0$','',regex=True)

log(f'Зареждане на SIGMA файла...', YELLOW)
df_sig = pd.read_excel(SIGMA_FILE, dtype={'ЕИК': str})
df_sig['ЕИК'] = df_sig['ЕИК'].astype(str).str.strip().str.replace(r'\.0$','',regex=True)

log(f'Зареждане на OPG файла (грантове)...', YELLOW)
df_opg = pd.read_excel(OPG_FILE, dtype={'ЕИК': str})
df_opg['ЕИК'] = df_opg['ЕИК'].astype(str).str.strip().str.replace(r'\.0$','',regex=True)

# Merge SIGMA → NAP (само НАП + SIGMA — без гранти за да няма _y суфикси)
sigma_cols = ['ЕИК','SIGMA участие','SIGMA обща сума (€)','SIGMA брой договори']
df = df_nap.merge(df_sig[sigma_cols], on='ЕИК', how='left')

# Грантовите данни четем директно от df_opg по ЕИК (lookup речник)
# Избягваме merge за да не получим _y суфикси при вече съществуващи колони
opg_idx = df_opg.set_index('ЕИК')
def get_opg(eik, col):
    """Търси стойност от opg.data.xlsx по ЕИК и колона."""
    try:
        val = opg_idx.at[eik, col]
        return safe_float(val)
    except (KeyError, TypeError):
        return 0.0

log(f'  Заредени {len(df):,} фирми', GREEN)

# ══════════════════════════════════════════════════════════════════════════════
# СТЪПКА 0 – ИЗГРАЖДАНЕ НА NAME → (EGN, PID) МОСТ
# ══════════════════════════════════════════════════════════════════════════════
# Проблем: едно лице може да е записано като:
#   „ИРИНА АЛЕКСАНДРОВА КОЛЕВА" с ЕГН (от data.txt, без person_id)
#   „Ирина Александрова Колева" с person_id (от gestapo, без ЕГН)
# Решение: нормализираме имената до ГЛАВНИ БУКВИ и ги използваме като мост.

name_profile = {}  # norm_name → {egn, pid, display_name}

for _, row in df.iterrows():
    for i in range(1, MAX_PEOPLE + 1):
        name = safe_str(row.get(f'Участник {i} ime'))
        egn  = safe_str(row.get(f'Участник {i} ЕГН'))
        pid  = norm_pid(safe_str(row.get(f'Участник {i} person_id')))
        if not name: continue
        nn = norm_name(name)
        if nn not in name_profile:
            name_profile[nn] = {'egn': '', 'pid': '', 'display_name': name}
        # Запазваме по-четимото изписване (с главни и малки) ако е налично
        if any(c.islower() for c in name):
            name_profile[nn]['display_name'] = name
        if len(egn) == 10 and egn.isdigit() and not name_profile[nn]['egn']:
            name_profile[nn]['egn'] = egn
        if pid and not name_profile[nn]['pid']:
            name_profile[nn]['pid'] = pid

def get_key(nn):
    """Canonical key: pid > egn > norm_name — гарантира уникалност."""
    p = name_profile.get(nn, {})
    if p.get('pid'): return f'pid_{p["pid"]}'
    if p.get('egn'): return f'egn_{p["egn"]}'
    return f'name_{nn}'

linked = sum(1 for p in name_profile.values() if p['egn'] and p['pid'])
log(f'  Уникални имена: {len(name_profile):,}  (свързани ЕГН+pid: {linked})', CYAN)

# ══════════════════════════════════════════════════════════════════════════════
# СТЪПКА 1 – ПРОФИЛИ НА УЧАСТНИЦИТЕ (с нормализирани имена)
# ══════════════════════════════════════════════════════════════════════════════
log_section('СТЪПКА 1 – ПРОФИЛИ НА УЧАСТНИЦИТЕ')

persons = {}

# Фирми, за които НАП няма сума в евро и се наложи превалутиране
nap_eur_fallback = []
# Слотове, в които едно лице се повтаря в едно и също дружество
dup_slots = 0

for _ridx, row in df.iterrows():
    eik      = safe_str(row.get('ЕИК'))
    stat     = safe_str(row.get('Статус'))
    nap_da   = safe_str(row.get('Длъжник към НАП')) == 'ДА'
    nap_lv   = safe_float(row.get('НАП сума (лв)'))
    nap_eur  = safe_float(row.get('НАП сума (евро)'))
    # Резервен вариант: ако НАП не е дала сума в евро, превалутираме по
    # фиксирания курс и броим случая, за да се види в лога.
    if nap_da and nap_eur <= 0 and nap_lv > 0:
        nap_eur = round(nap_lv / BGN_EUR_RATE, 2)
        nap_eur_fallback.append((eik, nap_lv))
    sig_da   = safe_str(row.get('SIGMA участие')) == 'ДА'
    sig_eur  = safe_float(row.get('SIGMA обща сума (€)'))
    inactive = is_inactive(stat)

    # Четирите нови критерия на ниво фирма — от df_opg директно по ЕИК
    eu_eur    = get_opg(eik, EU_COL)                           # Еврофондове
    dfz_eur   = get_opg(eik, 'ДФЗ (€)')                       # ДФЗ 
    grant_eur = sum(get_opg(eik, c) for c in GRANT_COLS)      # Грантове 

    for i in range(1, MAX_PEOPLE + 1):
        name = safe_str(row.get(f'Участник {i} ime'))
        role = safe_str(row.get(f'Участник {i} роля'))
        if not name: continue

        nn  = norm_name(name)
        key = get_key(nn)
        np_ = name_profile.get(nn, {})

        if key not in persons:
            persons[key] = {
                'name':           np_.get('display_name', name),
                'norm_name':      nn,
                'person_id':      np_.get('pid', ''),
                'egn':            np_.get('egn', ''),
                'roles':          set(),
                'firms_total':    0,
                'firms_active':   0,
                'firms_inactive': 0,
                # Критерий 1: НАП задължения
                'nap_lv':         0.0,
                'nap_eur':        0.0,
                'nap_firms':      0,
                # Критерий 2: Обществени поръчки
                'sigma_eur':      0.0,
                'sigma_firms':    0,
                # Критерий 3: Европейско финансиране 
                'eu_eur':         0.0,
                # Критерий 4а: ДФЗ 
                'dfz_eur':        0.0,
                # Критерий 4б: Грантове 
                'grant_eur':      0.0,
                'firm_eiks':      [],
                'seen_firms':     set(),
            }

        p = persons[key]

        # Едно лице често заема повече от един слот в едно дружество —
        # например „Управител" и „Едноличен собственик". Без тази
        # проверка дружеството и всичките му суми се броят по два пъти.
        firm_key = eik if eik else f'_row{_ridx}'
        if firm_key in p['seen_firms']:
            if role: p['roles'].add(role)
            dup_slots += 1
            continue
        p['seen_firms'].add(firm_key)

        p['firms_total']    += 1
        p['firms_inactive'] += int(inactive)
        p['firms_active']   += int(not inactive)
        p['firm_eiks'].append(eik)
        if role: p['roles'].add(role)
        if nap_da:
            p['nap_lv']  += nap_lv
            p['nap_eur'] += nap_eur
            p['nap_firms'] += 1
        if sig_da:    p['sigma_eur'] += sig_eur;  p['sigma_firms'] += 1
        if eu_eur:    p['eu_eur']    += eu_eur
        if dfz_eur:   p['dfz_eur']   += dfz_eur
        if grant_eur: p['grant_eur'] += grant_eur

log(f'  Уникални участници (след сливане): {len(persons):,}', BOLD)
if dup_slots:
    log(f'  ✔ {dup_slots} повторни слота (едно лице с няколко роли в едно '
        f'дружество) — броени по веднъж', GREEN)

if nap_eur_fallback:
    log(f'  ⚠ {len(nap_eur_fallback)} фирми без сума в евро от НАП — '
        f'превалутирани по {BGN_EUR_RATE}', YELLOW)
    for _eik, _lv in nap_eur_fallback[:10]:
        log(f'      ЕИК {_eik}: {_lv:,.2f} лв → {_lv / BGN_EUR_RATE:,.2f} €', GREY)
    if len(nap_eur_fallback) > 10:
        log(f'      ... и още {len(nap_eur_fallback) - 10}', GREY)
else:
    log('  ✔ Всички НАП суми са взети директно в евро от източника', GREEN)

# ══════════════════════════════════════════════════════════════════════════════
# СТЪПКА 2 – ЯДРО (≥ MIN_FIRMS)
# ══════════════════════════════════════════════════════════════════════════════
log_section(f'СТЪПКА 2 – ЯДРО (≥{MIN_FIRMS} фирми)')

core    = {k: v for k, v in persons.items() if v['firms_total'] >= MIN_FIRMS}
core_set = set(core.keys())

log(f'  В ядрото : {len(core):,}', GREEN+BOLD)
log(f'  Изолирани: {len(persons)-len(core):,}', GREY)

gd = Counter(person_group(v['firms_total']) for v in core.values())
for g in ['Организатор','Ключов','Активен','Участник']:
    log(f'    {g:15s}: {gd.get(g,0)}', CYAN)

# ══════════════════════════════════════════════════════════════════════════════
# СТЪПКА 3 – РЪБОВЕ
# ══════════════════════════════════════════════════════════════════════════════
log_section(f'СТЪПКА 3 – РЪБОВЕ (≥{MIN_SHARED} общи фирми)')

# Финансов профил на всяка фирма — от df (НАП/SIGMA) + get_opg (грантове)
eik_nap     = {}
eik_nap_eur = {}
eik_sig     = {}
eik_eu      = {}
eik_grant   = {}
eik_dfz     = {}
eik_inact   = {}
eik_has_fin = {}
for _, row in df.iterrows():
    eik = safe_str(row.get('ЕИК'))
    n   = safe_float(row.get('НАП сума (лв)'))
    ne  = safe_float(row.get('НАП сума (евро)'))
    if ne <= 0 and n > 0:
        ne = round(n / BGN_EUR_RATE, 2)
    s   = safe_float(row.get('SIGMA обща сума (€)'))
    eu  = get_opg(eik, EU_COL)
    gr  = sum(get_opg(eik, c) for c in GRANT_COLS)
    eik_nap[eik]     = n
    eik_nap_eur[eik] = ne
    eik_sig[eik]     = s
    eik_eu[eik]      = eu
    eik_grant[eik]   = gr
    eik_dfz[eik]     = get_opg(eik, 'ДФЗ (€)')
    eik_inact[eik]   = is_inactive(safe_str(row.get('Статус')))
    eik_has_fin[eik] = (n > 0 or s > 0 or eu > 0 or gr > 0)

# ЕИК → участници от ядрото
eik_to_core = defaultdict(list)
for _, row in df.iterrows():
    eik = safe_str(row.get('ЕИК'))
    for i in range(1, MAX_PEOPLE + 1):
        name = safe_str(row.get(f'Участник {i} ime'))
        if not name: continue
        key = get_key(norm_name(name))
        if key in core_set:
            eik_to_core[eik].append(key)

# Броим общи фирми за двойки
pair_eiks     = defaultdict(set)
pair_fin_eiks = defaultdict(set)
pair_nap      = defaultdict(float)
pair_nap_eur  = defaultdict(float)
pair_sigma    = defaultdict(float)
pair_eu       = defaultdict(float)
pair_grant    = defaultdict(float)

for eik, pkeys in eik_to_core.items():
    pkeys = list(set(pkeys))
    if len(pkeys) < 2: continue
    is_fin  = eik_has_fin.get(eik, False)
    nap_lv  = eik_nap.get(eik, 0.0)
    nap_eur = eik_nap_eur.get(eik, 0.0)
    sig_eur = eik_sig.get(eik, 0.0)
    eu_eur  = eik_eu.get(eik, 0.0)
    gr_eur  = eik_grant.get(eik, 0.0)
    for a, b in combinations(sorted(pkeys), 2):
        pair_eiks[(a,b)].add(eik)
        if is_fin:
            pair_fin_eiks[(a,b)].add(eik)
            pair_nap[(a,b)]     += nap_lv
            pair_nap_eur[(a,b)] += nap_eur
            pair_sigma[(a,b)] += sig_eur
            pair_eu[(a,b)]    += eu_eur
            pair_grant[(a,b)] += gr_eur

# Строим ръбовете
edges = []
for (a, b), eiks in pair_eiks.items():
    n_total = len(eiks)
    if n_total < MIN_SHARED: continue
    n_fin   = len(pair_fin_eiks.get((a,b), set()))
    edges.append({
        'Source':             core[a]['name'],
        'Source_ID':          a,
        'Target':             core[b]['name'],
        'Target_ID':          b,
        'Weight':             n_total,
        'Общи_фирми':         n_total,
        'Финансови_фирми':    n_fin,
        'Структурни_фирми':   n_total - n_fin,
        'НАП_дълг_общи_лв':   round(pair_nap.get((a,b), 0.0), 2),
        'НАП_дълг_общи_€':    round(pair_nap_eur.get((a,b), 0.0), 2),
        'Поръчки_общи_€':     round(pair_sigma.get((a,b), 0.0), 2),
        'Еврофондове_общи_€': round(pair_eu.get((a,b), 0.0), 2),
        'Грантове_общи_€':    round(pair_grant.get((a,b), 0.0), 2),
        'Тип_връзка':         edge_type(n_fin, n_total),
        'Фирми_ЕИК':          '; '.join(sorted(eiks)),
    })

edges.sort(key=lambda x: (-x['Weight'], -x['НАП_дълг_общи_лв']))

fin_cnt = sum(1 for e in edges if e['Тип_връзка']=='Финансова')
str_cnt = sum(1 for e in edges if e['Тип_връзка']=='Структурна')
mix_cnt = sum(1 for e in edges if e['Тип_връзка']=='Смесена')

log(f'  Общо ръбове: {len(edges):,}', GREEN+BOLD)
log(f'    Финансова : {fin_cnt}', RED if fin_cnt else GREY)
log(f'    Смесена   : {mix_cnt}', YELLOW)
log(f'    Структурна: {str_cnt}', GREY)

log(f'\n  Топ 10 връзки:', BOLD)
for e in edges[:10]:
    log(
        f'    {e["Source"][:26]:26s} ↔ {e["Target"][:26]:26s} '
        f'| общи={e["Weight"]:2d} | {e["Тип_връзка"]:12s} '
        f'| НАП={e["НАП_дълг_общи_лв"]:>12,.0f} лв '
        f'| SIGMA={e["Поръчки_общи_€"]:>10,.0f} €',
        CYAN
    )

# ══════════════════════════════════════════════════════════════════════════════
# СТЪПКА 4 – GEPHI_nodes.csv
# ══════════════════════════════════════════════════════════════════════════════
log_section('СТЪПКА 4 – ЗАПИС НА ФАЙЛОВЕТЕ')

nodes_rows = [{
    'Id':               k,
    'Label':            p['name'],
    'Person_ID':        p['person_id'],
    'EGN':              p['egn'],
    'Firms_Total':      p['firms_total'],
    'Firms_Active':     p['firms_active'],
    'Firms_Inactive':   p['firms_inactive'],
    'Pct_Inactive':     round(p['firms_inactive']/max(p['firms_total'],1)*100, 1),
    # Критерий 1: НАП задължения
    'NAP_Debt_LV':      round(p['nap_lv'], 2),
    'NAP_Debt_EUR':     round(p['nap_eur'], 2),
    'NAP_Firms':        p['nap_firms'],
    # Критерий 2: Обществени поръчки
    'Sigma_EUR':        round(p['sigma_eur'], 2),
    'Sigma_Firms':      p['sigma_firms'],
    # Критерий 3: Европейско финансиране 
    'EU_EUR':           round(p['eu_eur'], 2),
    # Критерий 4а: ДФЗ отделно
    'DFZ_EUR':          round(p['dfz_eur'], 2),
    # Критерий 4б: Грантове 
    'Grant_EUR':        round(p['grant_eur'], 2),
    'Roles':            '; '.join(sorted(p['roles'])),
    'Group':            person_group(p['firms_total']),
    'Weight':           p['firms_total'],
} for k, p in core.items()]

# ВАЖНО: колоните се изброяват изрично, за да има заглавен ред и когато
# списъкът е празен. pd.DataFrame([]) прави таблица БЕЗ колони, CSV-то
# излиза само с BOM и следващият скрипт гърми с „No columns to parse".
NODE_COLUMNS = [
    'Id', 'Label', 'Person_ID', 'EGN',
    'Firms_Total', 'Firms_Active', 'Firms_Inactive', 'Pct_Inactive',
    'NAP_Debt_LV', 'NAP_Debt_EUR', 'NAP_Firms',
    'Sigma_EUR', 'Sigma_Firms', 'EU_EUR', 'DFZ_EUR', 'Grant_EUR',
    'Roles', 'Group', 'Weight',
]
EDGE_COLUMNS = [
    'Source', 'Source_ID', 'Target', 'Target_ID', 'Weight',
    'Общи_фирми', 'Финансови_фирми', 'Структурни_фирми',
    'НАП_дълг_общи_лв', 'НАП_дълг_общи_€', 'Поръчки_общи_€',
    'Еврофондове_общи_€', 'Грантове_общи_€', 'Тип_връзка', 'Фирми_ЕИК',
]

nodes_df = pd.DataFrame(nodes_rows, columns=NODE_COLUMNS)
if len(nodes_df):
    nodes_df = nodes_df.sort_values('Firms_Total', ascending=False)
nodes_df.to_csv(NODES_OUT, index=False, encoding='utf-8-sig')
log(f'  ✔ GEPHI_nodes.csv  ({len(nodes_df)} възела)', GREEN)

# GEPHI_edges.csv
edges_df = pd.DataFrame(edges, columns=EDGE_COLUMNS)
edges_df.to_csv(EDGES_OUT, index=False, encoding='utf-8-sig')
log(f'  ✔ GEPHI_edges.csv  ({len(edges_df)} ръба)', GREEN)

if not len(edges_df):
    log('', RESET)
    log('  ⚠ НЯМА НИТО ЕДНА ВРЪЗКА между участниците в ядрото.', YELLOW+BOLD)
    log(f'    Това не е грешка — просто никои двама от {len(nodes_df)} души', GREY)
    log(f'    не делят поне {MIN_SHARED} общи фирми.', GREY)
    log('    Докладът ще се направи, но графът ще е без линии.', GREY)
    log('    Ако очакваш връзки, провери обхвата на data.txt.', GREY)

# ══════════════════════════════════════════════════════════════════════════════
# СТЪПКА 4б – СУМИ ПО УНИКАЛНИ ФИРМИ (GEPHI_totals.json)
# ══════════════════════════════════════════════════════════════════════════════
# ВАЖНО: сборът на профилите по участници НЕ е сборът по фирми. Ако една
# фирма има трима участници от ядрото, дългът ѝ влиза в три профила.
# За обобщените статистики броим всяка фирма по веднъж.

core_eiks = set()
for _p in core.values():
    core_eiks.update(e for e in _p['firm_eiks'] if e)

def _sum_unique(d):
    return round(sum(d.get(e, 0.0) for e in core_eiks), 2)

def _count_unique(d):
    return sum(1 for e in core_eiks if d.get(e, 0.0) > 0)

participations   = sum(p['firms_total'] for p in core.values())
part_inactive    = sum(p['firms_inactive'] for p in core.values())
firms_inactive_u = sum(1 for e in core_eiks if eik_inact.get(e, False))

totals = {
    'generated':        datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    'min_firms':        MIN_FIRMS,
    'min_shared':       MIN_SHARED,
    'bgn_eur_rate':     BGN_EUR_RATE,
    'core_persons':     len(core),
    'edges':            len(edges),
    # Фирми — по уникален ЕИК
    'firms_unique':     len(core_eiks),
    'firms_inactive':   firms_inactive_u,
    'firms_active':     len(core_eiks) - firms_inactive_u,
    # Участия — сборът на профилите (едно лице × една фирма)
    'participations':          participations,
    'participations_inactive': part_inactive,
    # Суми по уникални фирми
    'nap_lv':           _sum_unique(eik_nap),
    'nap_eur':          _sum_unique(eik_nap_eur),
    'nap_firms':        _count_unique(eik_nap_eur),
    'sigma_eur':        _sum_unique(eik_sig),
    'sigma_firms':      _count_unique(eik_sig),
    'eu_eur':           _sum_unique(eik_eu),
    'eu_firms':         _count_unique(eik_eu),
    'dfz_eur':          _sum_unique(eik_dfz),
    'dfz_firms':        _count_unique(eik_dfz),
    'grant_eur':        _sum_unique(eik_grant),
    'grant_firms':      _count_unique(eik_grant),
    # Лица с ненулева стойност — за подзаглавията
    'persons_nap':      sum(1 for p in core.values() if p['nap_eur']   > 0),
    'persons_sigma':    sum(1 for p in core.values() if p['sigma_eur'] > 0),
    'persons_eu':       sum(1 for p in core.values() if p['eu_eur']    > 0),
    'persons_dfz':      sum(1 for p in core.values() if p['dfz_eur']   > 0),
    'persons_grant':    sum(1 for p in core.values() if p['grant_eur'] > 0),
}

with open(TOTALS_OUT, 'w', encoding='utf-8') as _f:
    json.dump(totals, _f, ensure_ascii=False, indent=2)
log(f'  ✔ GEPHI_totals.json ({len(core_eiks)} уникални фирми)', GREEN)

# Показваме разликата, за да е ясно колко е било надуването
_naive_nap = sum(p['nap_eur'] for p in core.values())
if totals['nap_eur'] > 0:
    _factor = _naive_nap / totals['nap_eur']
    log(f'    НАП по уникални фирми : {totals["nap_eur"]:>15,.2f} €', CYAN)
    log(f'    Сбор по участници     : {_naive_nap:>15,.2f} €  ({_factor:.2f}x)', GREY)

# ══════════════════════════════════════════════════════════════════════════════
# СТЪПКА 5 – PERSONS_REPORT.XLSX
# ══════════════════════════════════════════════════════════════════════════════
report_rows = [{
    'Пълно_име':           p['name'],
    'Person_ID':           p['person_id'],
    'ЕГН':                 p['egn'],
    'Група':               person_group(p['firms_total']),
    'Брой_фирми_общо':     p['firms_total'],
    'Активни_фирми':       p['firms_active'],
    'Неактивни_заличени':  p['firms_inactive'],
    '%_Неактивни':         round(p['firms_inactive']/max(p['firms_total'],1)*100,1),
    # Критерий 1: НАП задължения
    'НАП_дълг_(лв)':       round(p['nap_lv'], 2),
    'НАП_дълг_(€)':        round(p['nap_eur'], 2),
    'НАП_фирми_длъжници':  p['nap_firms'],
    # Критерий 2: Обществени поръчки
    'Поръчки_(€)':         round(p['sigma_eur'], 2),
    'Поръчки_фирми':       p['sigma_firms'],
    # Критерий 3: Европейско финансиране 
    'Еврофондове_(€)':     round(p['eu_eur'], 2),
    # Критерий 4а: ДФЗ отделно
    'ДФЗ_(€)':             round(p['dfz_eur'], 2),
    # Критерий 4б: Грантове 
    'Грантове_(€)':        round(p['grant_eur'], 2),
    'Роли':                '; '.join(sorted(p['roles'])),
    'ЕИК_на_фирмите':      '; '.join(p['firm_eiks']),
} for _, p in core.items()]

report_df = pd.DataFrame(report_rows).sort_values(
    ['Брой_фирми_общо','НАП_дълг_(лв)'], ascending=[False, False]
)
report_df.to_excel(REPORT_OUT, index=False, engine='openpyxl')

# Форматиране
wb = load_workbook(REPORT_OUT)
ws = wb.active
hdr = [c.value for c in ws[1]]

GROUP_COLORS = {
    'Организатор': ('FF4444','FFFFFF'),
    'Ключов':      ('FF8C00','FFFFFF'),
    'Активен':     ('FFD700','000000'),
    'Участник':    ('E8F4FD','000000'),
}

def gi(name):
    try: return hdr.index(name)+1
    except: return None

# Заглавен ред
for ci in range(1, len(hdr)+1):
    c = ws.cell(row=1, column=ci)
    c.fill = PatternFill('solid', start_color='1F4E79')
    c.font = Font(bold=True, color='FFFFFF', name='Calibri', size=10)
    c.alignment = Alignment(horizontal='center', vertical='center')

col_grp   = gi('Група')
col_nap   = gi('НАП_дълг_(лв)')
col_nap_e = gi('НАП_дълг_(€)')
col_sigma = gi('Поръчки_(€)')
col_eu    = gi('Еврофондове_(€)')
col_dfz   = gi('ДФЗ_(€)')
col_grant = gi('Грантове_(€)')
col_pct   = gi('%_Неактивни')
col_name  = gi('Пълно_ime')
col_roles = gi('Роли')
col_eiks  = gi('ЕИК_на_фирмите')

for ri in range(2, ws.max_row+1):
    grp = ws.cell(row=ri, column=col_grp).value if col_grp else ''
    bg, fg = GROUP_COLORS.get(str(grp), ('FFFFFF','000000'))
    rf = PatternFill('solid', start_color=bg)
    fn = Font(color=fg, name='Calibri', size=10)

    for ci in range(1, len(hdr)+1):
        c = ws.cell(row=ri, column=ci)
        c.fill = rf; c.font = fn
        c.alignment = Alignment(
            vertical='center',
            horizontal='left' if ci in [col_name, col_roles, col_eiks] else 'center'
        )

    if col_nap:   ws.cell(row=ri,column=col_nap).number_format   = '#,##0.00'
    if col_nap_e: ws.cell(row=ri,column=col_nap_e).number_format = '#,##0.00'
    if col_sigma: ws.cell(row=ri,column=col_sigma).number_format = '#,##0.00'
    if col_eu:    ws.cell(row=ri,column=col_eu).number_format    = '#,##0.00'
    if col_dfz:   ws.cell(row=ri,column=col_dfz).number_format   = '#,##0.00'
    if col_grant: ws.cell(row=ri,column=col_grant).number_format = '#,##0.00'
    if col_pct:   ws.cell(row=ri,column=col_pct).number_format   = '0.0'

col_widths = {
    'Пълно_ime':35,'Person_ID':12,'ЕГН':14,'Група':14,
    'Брой_фирми_общо':16,'Активни_фирми':14,'Неактивни_заличени':18,
    '%_Неактивни':14,
    'НАП_дълг_(лв)':18,'НАП_дълг_(€)':18,'НАП_фирми_длъжници':18,
    'Поръчки_(€)':18,'Поръчки_фирми':14,
    'Еврофондове_(€)':18,'ДФЗ_(€)':16,'Грантове_(€)':18,
    'Роли':40,'ЕИК_на_фирмите':60,
}
for col_name_w, width in col_widths.items():
    idx = gi(col_name_w)
    if idx: ws.column_dimensions[get_column_letter(idx)].width = width

ws.freeze_panes = 'A2'
ws.auto_filter.ref = ws.dimensions
wb.save(REPORT_OUT)
log(f'  ✔ persons_report.xlsx  ({len(report_df)} участника)', GREEN)

# ══════════════════════════════════════════════════════════════════════════════
# ФИНАЛЕН ОТЧЕТ
# ══════════════════════════════════════════════════════════════════════════════
total_nap     = sum(v['nap_lv']  for v in core.values())
total_nap_eur = sum(v['nap_eur'] for v in core.values())
total_sigma = sum(v['sigma_eur'] for v in core.values())
total_eu    = sum(v['eu_eur']    for v in core.values())
total_dfz   = sum(v['dfz_eur']   for v in core.values())
total_grant = sum(v['grant_eur'] for v in core.values())

log_section('100% ГОТОВО!')
log(f'  Участници в ядрото  : {len(core):,}', BOLD)
log(f'  Уникални фирми      : {len(core_eiks):,}  '
    f'(активни={totals["firms_active"]} / заличени={totals["firms_inactive"]})', BOLD)
log(f'  Фирмени участия     : {participations:,}', GREY)
log(f'  Ръбове              : {len(edges):,}  (Фин={fin_cnt} / Смес={mix_cnt} / Стр={str_cnt})', BOLD)
log(f'\n  ── По УНИКАЛНИ фирми (за публикация) ──', BOLD)
log(f'  Общ НАП дълг        : {totals["nap_eur"]:>15,.0f} €  '
    f'({totals["nap_firms"]} фирми / {totals["persons_nap"]} лица)', YELLOW)
log(f'  Обществени поръчки  : {totals["sigma_eur"]:>15,.0f} €', CYAN)
log(f'  Европейско фин.     : {totals["eu_eur"]:>15,.0f} €', GREEN)
log(f'  ДФЗ                 : {totals["dfz_eur"]:>15,.0f} €', GREEN)
log(f'  Грантове            : {totals["grant_eur"]:>15,.0f} €', GREEN)
log(f'\n  ── Сбор по участници (двойно броене) ──', GREY)
log(f'  Общ НАП дълг (ядро) : {total_nap:>15,.0f} лв', GREY)
log(f'  Общ НАП дълг (ядро) : {total_nap_eur:>15,.0f} €', GREY)

# Контрола: сверяваме официалната еврова сума срещу изчислената по курса.
_expected_eur = total_nap / BGN_EUR_RATE if BGN_EUR_RATE else 0.0
_delta = abs(total_nap_eur - _expected_eur)
if total_nap > 0:
    _pct = _delta / _expected_eur * 100 if _expected_eur else 0.0
    if _pct > 0.5:
        log(f'  ⚠ Разминаване евро/лева: {_delta:,.2f} € ({_pct:.2f}%) — '
            f'провери източника', RED+BOLD)
    else:
        log(f'  ✔ Контрола евро/лева: разлика {_delta:,.2f} € ({_pct:.3f}%)', GREEN)
log(f'  Обществени поръчки  : {total_sigma:>15,.0f} €', GREY)
log(f'  Европейско фин.     : {total_eu:>15,.0f} €', GREY)
log(f'  ДФЗ                 : {total_dfz:>15,.0f} €', GREY)
log(f'  Грантове            : {total_grant:>15,.0f} €', GREY)
log(f'\n  Файлове:', BOLD)
log(f'    {NODES_OUT}', GREEN)
log(f'    {EDGES_OUT}', GREEN)
log(f'    {REPORT_OUT}', GREEN)
log(f'    {TOTALS_OUT}', GREEN)
log(f'\n  Инструкция за Gephi:', BOLD)
log(f'    1. File → Import Spreadsheet → GEPHI_nodes.csv (Nodes table)', GREY)
log(f'    2. File → Import Spreadsheet → GEPHI_edges.csv (Edges table, Undirected)', GREY)
log(f'    3. Layout → ForceAtlas 2 → Run 30 сек', GREY)
log(f'    4. Appearance → Node Size по „Firms_Total"  (мин=5, макс=50)', GREY)
log(f'    5. Appearance → Node Color по „Group"', GREY)
log(f'    6. Appearance → Edge Color по „Тип_връзка"', GREY)
log(f'    7. Filters → Edges → Edge Weight ≥ 2', GREY)
_log_fh.close()