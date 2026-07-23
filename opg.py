# -*- coding: utf-8 -*-
"""
ОПГ СКРИПТ – GESTAPO ВЕРСИЯ 2
══════════════════════════════════════════════════════════════════════════════
ДВА НЕЗАВИСИМИ ЦИКЪЛА:

  ЦИКЪЛ 1 – ОСНОВЕН  →  opg.data.xlsx
    • ВСИЧКИ фирми от data.txt (depth=0), включително тези, които вече
      имат участници — от тях идват данните за финансиранията
    • При 100% завършване → записва Excel ВЕДНАГА
    • Записва намерените вложени фирми в temp_shapka.jsonl

  ЦИКЪЛ 2 – ШАПКА  →  shapka.xlsx
    • Обработва вложените фирми открити по време на Цикъл 1
    • Само един цикъл (depth=1), без по-нататъшно разклоняване
    • Филтрира общини, държавни институции и хъб-фирми

ФИЛТРИ ЗА ВЛОЖЕНИ ФИРМИ:
  • Публични институции → пропускат се
  • ЕИК започващ с 000 → пропуска се
  • Максимум MAX_NESTED_PER_FIRM вложени фирми от един запис

СЛИВАНЕ НА УЧАСТНИЦИТЕ:
  data.txt носи ЕГН, но няма person_id, роля и брой организации.
  Gestapo носи тях, но не дава ЕГН и изписва имената другояче.
  Затова двата източника се СЛИВАТ по нормализирано име, вместо единият
  да замества другия:
    • ЕГН от data.txt е водещо и не се презаписва
    • person_id, роля и брой организации идват от gestapo
    • лице само в data.txt се запазва
    • лице само в gestapo се добавя (исторически участник)

ЗАЩИТА НА ДАННИТЕ:
  • Ако gestapo не върне наименование → пазим оригинала
  • Ако gestapo върне 0 участници → пазим оригиналните
  • Дубликати по ЕИК се сливат в един ред (флагът остава информативен)
  • Rate-limit → автоматично изчакване и повторен опит
══════════════════════════════════════════════════════════════════════════════
"""

import re, os, json, time, datetime, shutil
from collections import defaultdict
import pandas as pd
import requests
from bs4 import BeautifulSoup
from tqdm import tqdm

def norm_name(n):
    """ГЛАВНИ БУКВИ без излишни интервали.

    data.txt идва от Сиела и често е с главни букви, gestapo връща имената
    с малки. Без нормализация „ИВАН ПЕТРОВ ГЕОРГИЕВ" и „Иван Петров Георгиев"
    са различни хора — ЕГН-то се губи и лицето се раздвоява в мрежата.
    """
    return ' '.join(str(n or '').upper().split())


def safe_str(val, default='') -> str:
    if val is None: return default
    try:
        if pd.isna(val): return default
    except (TypeError, ValueError): pass
    s = str(val).strip()
    return default if s in ('nan', '<NA>', 'None', '') else s

# ══════════════════════════════════════════════════════════════════════════════
# КОНФИГУРАЦИЯ
# ══════════════════════════════════════════════════════════════════════════════
INPUT_FILE    = r'C:\python apps\opg filter\data.txt'
MAIN_OUTPUT   = r'C:\python apps\opg filter\opg.data.xlsx'
SHAPKA_OUTPUT = r'C:\python apps\opg filter\shapka.xlsx'
TEMP_MAIN     = r'C:\python apps\opg filter\temp_processing.jsonl'
TEMP_SHAPKA   = r'C:\python apps\opg filter\temp_shapka.jsonl'
TEMP_FOLDER   = r'C:\python apps\opg filter\temp'
LOG_FILE      = r'C:\python apps\opg filter\opg_run.log'
EGN_LOOKUP    = r'C:\python apps\opg filter\egn_lookup.json'

BASE_URL            = 'https://gestapo.bg'
MAX_PEOPLE          = 30
AUTOSAVE_N          = 25
BASE_SLEEP          = 2.0
RATE_WAIT           = 30 * 60
RATE_CHECK          = 60
MAX_RETRIES         = 5
MAX_NESTED_PER_FIRM = 8

INSTITUTION_KEYWORDS = [
    'ОБЩИНА', 'МИНИСТЕРСТВО', 'МИНИСТЕРСКИ СЪВЕТ', 'АГЕНЦИЯ',
    'ИЗПЪЛНИТЕЛНА АГЕНЦИЯ', 'ДЪРЖАВНА АГЕНЦИЯ', 'ОБЛАСТНА АДМИНИСТРАЦИЯ',
    'НАРОДНО СЪБРАНИЕ', 'ПРЕЗИДЕНТСТВО', 'ПРОКУРАТУРА', 'СЪДИЛИЩЕ',
    'НАЦИОНАЛНА АГЕНЦИЯ', 'КОМИСИЯ', 'УНИВЕРСИТЕТ', 'АКАДЕМИЯ',
    'БОЛНИЦА', 'МБАЛ', 'УМБАЛ', 'ДИСПАНСЕР', 'ПОЛИКЛИНИКА',
    'ЧИТАЛИЩЕ', 'МУЗЕЙ', 'ТЕАТЪР', 'ФИЛХАРМОНИЯ', 'ОПЕРА',
    'НАПОИТЕЛНИ СИСТЕМИ', 'БУЛГАРГАЗ', 'БДЖ', 'НОИ', 'НЗОК',
]

# ══════════════════════════════════════════════════════════════════════════════
# КОНФИГУРАЦИЯ НА ФИНАНСИРАНИЯ
# ══════════════════════════════════════════════════════════════════════════════
# Финансиращи (без обществени поръчки — те са в SIGMA)
# Изключени: Социални услуги (само удостоверения, без парични стойности)
#             Столична програма (2017-2018, малко фирми, не е относимо)
GRANT_SOURCES = [
    'Еврофондове',
    'Еразъм+',
    'Държавен фонд "Земеделие"',
    'Норвежи финансов механизъм',
    'Тръст за социална алтернатива',
    'Фонд "Активни граждани"',
    'Фондация "Лале"',
    'Фондация "Америка за България"',
    'Фонд "Обединени срещу Covid-19"',
    'Фондация "Чарлз Стюарт Мот"',
]

# ── Начало на нов проект по финансиращ ───────────────────────────────────────
# Конкретни ключове за всеки финансиращ — проверени ръчно.
# БЕЗ двоеточие — b.get_text(strip=True) не включва ':'.
GRANT_PROJECT_STARTS = {
    'Еврофондове': [
        'Бенефициент по проект',   # ← най-честото начало
        'Партньор по проект',
        'ИСУН',                    # резервно — понякога е първи таг
    ],
    'Еразъм+': [
        'Партньор по проект',
        'Бенефициент по проект',
        'Категория',
    ],
    'Държавен фонд "Земеделие"': [
        'Вид',                     # всяко плащане започва с Вид: Схема...
        'Основание',
    ],
    'Норвежи финансов механизъм': [
        'Партньор по проект',
        'Бенефициент по проект',
        'Минимална помощ по проект',
    ],
    'Тръст за социална алтернатива': [
        'Проект',
    ],
    'Фонд "Активни граждани"': [
        'Бенефициент по проект',
        'Вх. №',
    ],
    'Фондация "Лале"': [
        'Проект',
    ],
    'Фондация "Америка за България"': [
        'Проект',
    ],
    'Фонд "Обединени срещу Covid-19"': [
        'Проект',
    ],
    'Фондация "Чарлз Стюарт Мот"': [
        'Проект',
    ],
}

# ── Ключова дума за сума по финансиращ ───────────────────────────────────────
# Само конкретни ключове — без fallback.
# При липса → проектът се пропуска и се логва предупреждение за диагностика.
GRANT_AMOUNT_PRIORITY = {
    'Еврофондове': [
        'Общ бюджет',          # реално усвоеното — приоритет
        'БФП',                 # резерва ако Общ бюджет липсва
        'Одобрен бюджет БФП',  # последна опция
    ],
    'Еразъм+': [
        'Бюджет',
    ],
    'Държавен фонд "Земеделие"': [
        'Субсидия',
        'Стойност',
    ],
    'Норвежи финансов механизъм': [
        'Бюджет',
        'БФП',
    ],
    'Тръст за социална алтернатива': [
        'Стойност',
    ],
    'Фонд "Активни граждани"': [
        'Стойност',
    ],
    'Фондация "Лале"': [
        'Стойност',
    ],
    'Фондация "Америка за България"': [
        'Стойност',
    ],
    'Фонд "Обединени срещу Covid-19"': [
        'Стойност',
    ],
    'Фондация "Чарлз Стюарт Мот"': [
        'Стойност',
    ],
}

# Курсове за конвертиране към EUR (фиксиран BGN, приблизителен USD)
GRANT_CURRENCY_RATES = {
    'лв':  1 / 1.95583,
    'лв.': 1 / 1.95583,
    'bgn': 1 / 1.95583,
    'eur': 1.0,
    'EUR': 1.0,
    '€':   1.0,
    'usd': 0.92,
    'USD': 0.92,
}

HTTP_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
    'Accept-Language': 'bg-BG,bg;q=0.9',
    'Accept': 'text/html,application/xhtml+xml',
    'Referer': 'https://gestapo.bg/',
}

# ══════════════════════════════════════════════════════════════════════════════
# LOGGING
# ══════════════════════════════════════════════════════════════════════════════
RESET="\033[0m"; BOLD="\033[1m"; RED="\033[91m"; GREEN="\033[92m"
YELLOW="\033[93m"; CYAN="\033[96m"; GREY="\033[90m"; BLUE="\033[94m"; MAGENTA="\033[95m"

_log_fh = open(LOG_FILE, 'a', encoding='utf-8')

def log(msg, color=RESET, prefix=''):
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    print(f'{GREY}[{ts}]{RESET} {color}{prefix}{msg}{RESET}')
    _log_fh.write(f'[{ts}] {prefix}{msg}\n')
    _log_fh.flush()

def log_section(t):
    s='═'*70; log(s,CYAN); log(f'  {t}',CYAN+BOLD); log(s,CYAN)

def log_phase(t):
    log('',CYAN); log(f'  ██  {t}  ██',CYAN+BOLD); log('',CYAN)

def log_stats(df, label=''):
    total=len(df); proc=int((df['Processed']==1).sum()); wp=int((df['Брой участници']>0).sum())
    log_section(f'СТАТИСТИКИ {label}')
    log(f'  Общо    : {total}',BOLD); log(f'  Обработени: {proc}',GREEN)
    log(f'  С участници: {wp}',CYAN); log(f'  Чакат: {total-proc}',YELLOW)

def log_skip(eik, r): log(f'  ⚠ ПРОПУСНАТА {eik}: {r}',YELLOW)
def log_error(eik, e): log(f'  ✖ ГРЕШКА {eik}: {e}',RED)

def log_firm(eik, name, status, n, phase, pn=False, pp=False):
    sc=GREEN if 'развиващ' in status else (RED if 'заличен' in status else YELLOW)
    log(f'✔ [{phase}] ЕИК={eik}',BLUE)
    flag=f'  {YELLOW}[запазено]{RESET}' if pn else ''
    log(f'    Фирма: {name}{flag}',BOLD)
    log(f'    Статус: {status}',sc); log(f'    Участници: {n}',CYAN)
    if pp: log(f'    {YELLOW}⚠ gestapo върна 0 → запазени оригиналните{RESET}',YELLOW)

def log_grants(grants_data: dict):
    """Логва резюме на финансиранията за текущата фирма."""
    total = grants_data.get('__total_eur__', 0.0)
    if not total or total == 0:
        return
    log(f'    💶 Финансирания общо: {total:>12,.2f} €', MAGENTA+BOLD)
    for src, data in grants_data.items():
        if src == '__total_eur__':
            continue
        cnt  = data['count']
        eur  = data['total_eur']
        proj = 'проект' if cnt == 1 else 'проекта'
        log(f'       • {src}: {cnt} {proj} → {eur:,.2f} €', MAGENTA)

def log_person(pos, name, role, pid, egn, org):
    # Полетата без стойност се изписват като тире, а не като None или nan —
    # иначе всеки ред от data.txt изглежда като грешка.
    def _v(x):
        s = safe_str(x)
        return s if s else '—'
    log(f'    👤 [{pos}] {name}  (роля:{_v(role)} | pid={_v(pid)} | '
        f'ЕГН={_v(egn)} | орг.:{_v(org)})',GREY)

# ══════════════════════════════════════════════════════════════════════════════
# GESTAPO ПАРСВАНЕ
# ══════════════════════════════════════════════════════════════════════════════
ROLE_KEYWORDS = [
    'Управители','Съдружници','Едноличен собственик на капитала',
    'Едноличен собственик','Представители на юридическо лице',
    'Представители','Действителни собственици','Съвет на директорите',
    'Изпълнителни директори','Прокуристи','Членове на УС','Лице за контакт',
]

STATUS_MAP = {
    'заличен':'заличен търговец','ликвидация':'в ликвидация',
    'несъстоятелност':'в несъстоятелност','прекратена':'прекратена','неактивен':'неактивен',
}

def clean_firm_name(fn):
    """Маха залепения статус от името на фирмата.

    Редът в data.txt често е „ФИРМА ЕООД, заличен, ЕИК: 123456789".
    Разделянето по ЕИК оставя статуса в името, а правилото „по-дългото
    име печели" после предпочита точно замърсения вариант.
    """
    fn = re.split(r',\s*(?:' + '|'.join(STATUS_MAP.keys()) + r')\b',
                  fn, flags=re.IGNORECASE)[0]
    return ' '.join(fn.split()).strip(' ,')


def detect_status(t):
    for k,v in STATUS_MAP.items():
        if k in t: return v
    return 'развиващ дейност'

def is_institution(name: str, eik: str) -> bool:
    nu = name.upper()
    if any(kw in nu for kw in INSTITUTION_KEYWORDS): return True
    if re.match(r'^000\d{6}$', eik or ''): return True
    return False

def _is_rate_limited(text, code=200):
    if code==429: return True
    ind=['Достигнат е максимално допустимият брой заявки','временно блокиран','temporarily blocked','Too Many Requests']
    h=text[:2000]
    return any(i.lower() in h.lower() for i in ind)

def _safe_get(session, url, pbar=None):
    retries=0
    while True:
        try:
            r=session.get(url,headers=HTTP_HEADERS,timeout=20)
            if _is_rate_limited(r.text,r.status_code):
                log('  ⛔  RATE LIMIT – изчакване 30 мин',RED+BOLD)
                if pbar: pbar.set_description('⛔ RATE LIMIT...')
                waited=0
                while True:
                    time.sleep(RATE_CHECK); waited+=RATE_CHECK
                    log(f'  ⏳ Изчакал {waited//60} мин...',YELLOW)
                    try:
                        t=session.get(f'{BASE_URL}/Search?page=1&name_org=201633548',headers=HTTP_HEADERS,timeout=15)
                        if not _is_rate_limited(t.text,t.status_code):
                            log('  ✔ Достъпът е възстановен!',GREEN+BOLD)
                            if pbar: pbar.set_description('Обработка от gestapo.bg')
                            break
                    except: pass
                continue
            if r.status_code==200: return r
            retries+=1
            if retries>=MAX_RETRIES: return None
            time.sleep(BASE_SLEEP*2)
        except requests.exceptions.Timeout:
            retries+=1
            if retries>=MAX_RETRIES: return None
            time.sleep(BASE_SLEEP*3)
        except Exception as e:
            log(f'  ✖ Грешка: {e}',RED); return None

def _extract_people(soup):
    people=[]; current_role='неизвестна'; seen=set()
    for elem in soup.descendants:
        if not hasattr(elem,'name'): continue
        if elem.name=='b':
            txt=elem.get_text(strip=True)
            if any(k in txt for k in ROLE_KEYWORDS): current_role=txt
            continue
        if elem.name!='a': continue
        href=elem.get('href','')
        pid_m=re.search(r'[?&]person=(\d+)',href)
        if pid_m:
            pid=pid_m.group(1)
            name=' '.join(elem.get_text().split()).strip()
            if not name: continue
            org=None
            for s in elem.next_siblings:
                m=re.search(r'Участва в (\d+)',str(s))
                if m: org=int(m.group(1)); break
            key=(pid,current_role)
            if key not in seen:
                seen.add(key)
                people.append({'name':name,'person_id':pid,'role':current_role,
                               'org_count':org,'is_firm':False,'firm_eik':None})
            continue
        eik_m=re.search(r'name_org=(\d{9,})',href)
        if eik_m and 'person=' not in href:
            feik=eik_m.group(1)
            lt=' '.join(elem.get_text().split()).strip()
            if lt==feik or lt.isdigit():
                prev=elem.find_previous('a',href=re.compile(r'[?&]org=\d+'))
                fname=' '.join(prev.get_text().split()).strip() if prev else feik
            else: fname=lt
            if fname:
                key=(feik,current_role)
                if key not in seen:
                    seen.add(key)
                    people.append({'name':fname,'person_id':None,'role':current_role,
                                   'org_count':None,'is_firm':True,'firm_eik':feik})
    return people

def _parse_grant_eur(text: str) -> float:
    """Конвертира парична стойност към EUR.
    Обработва: '17 279,00 лв', '145 015,00 EUR', '25 501,00 USD',
               '69 050 лв' (без десетични), кирилска Е в EUR, nbsp символи.
    """
    if not text:
        return 0.0
    # Нормализиране: неразривно пространство, кирилска Е/У → латински
    text = (text
            .replace('\xa0', ' ')       # nbsp → space
            .replace('\u0415', 'E')     # кирилска Е → латинска E
            .replace('\u0423', 'U')     # кирилска У → латинска U
            .replace('\u0420', 'R')     # кирилска Р → латинска R (EUR)
            .strip())
    # Regex: число с или без десетични + валута
    m = re.search(
        r'([\d\s]+(?:[,.]\d+)?)\s*(лв\.?|eur|€|usd|bgn)',
        text, re.IGNORECASE
    )
    if not m:
        return 0.0
    num_str = m.group(1).replace(' ', '').replace(',', '.')
    currency = m.group(2).strip().lower().rstrip('.')
    try:
        num = float(num_str)
    except ValueError:
        return 0.0
    rate = GRANT_CURRENCY_RATES.get(currency,
           GRANT_CURRENCY_RATES.get(m.group(2).strip(), 1.0))
    return round(num * rate, 2)


def _extract_grants(soup) -> dict:
    """
    Извлича финансиранията от HTML на gestapo страница.
    Игнорира Обществени поръчки (те са в SIGMA).

    Структурата в HTML-а е:
      <b>Еврофондове</b>: 5 проекта Покажи Скрий
      <b>ИСУН</b>: BG051PO001...
      <b>Одобрен бюджет БФП</b>: 17 279,00 лв
      ...

    Подходът: обхождаме <b> тагове и вземаме next_sibling като стойност.
    get_text(separator=newline) НЕ работи защото разделя ключа от стойността.

    Връща dict:
    {
      'Еврофондове':   {'total_eur': 633376.93, 'count': 5},
      'Еразъм+':       {'total_eur': 145015.00, 'count': 1},
      ...
      '__total_eur__': 1139860.23
    }
    """
    results = {}
    current_src = None
    current_project = {}   # буфер за текущия проект {ключ: стойност}
    projects = []          # EUR стойности за текущия финансиращ

    def flush_project():
        """Взима сумата от текущия проект по конкретния приоритет.
        Без fallback — ако ключовете за текущия финансиращ не намерят сума,
        проектът се пропуска и се логва предупреждение.
        """
        if not current_project or current_src is None:
            return
        keys = GRANT_AMOUNT_PRIORITY.get(current_src)
        if not keys:
            # Финансиращ без конфигуриран приоритет → логваме и пропускаме
            log(f'    ⚠ Липсва GRANT_AMOUNT_PRIORITY за: {current_src!r}', YELLOW)
            return
        for k in keys:
            val = current_project.get(k, '')
            if val:
                eur = _parse_grant_eur(val)
                if eur > 0:
                    projects.append(eur)
                    return
        # Нито един приоритетен ключ не е намерен → логваме за диагностика
        found_keys = list(current_project.keys())
        log(f'    ⚠ [{current_src}] Не е намерена сума. Намерени ключове: {found_keys}', YELLOW)

    def save_source():
        nonlocal projects
        if current_src and projects:
            results[current_src] = {
                'total_eur': round(sum(projects), 2),
                'count':     len(projects),
            }
        projects = []

    # Обхождаме всички <b> тагове — структурата е <b>Ключ</b>: Стойност
    for b in soup.find_all('b'):
        key = b.get_text(strip=True)
        if not key:
            continue

        # Стойността е в next_sibling(s) след <b>.
        # Може да е: NavigableString ': 145 015,00 EUR'
        # или:       <span itemprop="amount">...<span itemprop="value">145 015,00</span>
        #                                       <span itemprop="currency">EUR</span></span>
        val = ''
        for sib in b.next_siblings:
            # Спираме при следващ <b> таг — нов ключ
            if hasattr(sib, 'name') and sib.name == 'b':
                break
            # Ако sibling е HTML таг (span, a и т.н.) → вземаме текста му
            if hasattr(sib, 'get_text'):
                raw = sib.get_text(separator=' ', strip=True)
            else:
                raw = str(sib)
            raw = raw.strip().lstrip(':').strip()
            raw = re.sub(r'\s*(Покажи|Скрий)\s*', '', raw).strip()
            raw = raw.split('\n')[0].strip()
            if raw:
                val = raw
                break

        # Нов финансиращ?
        found_src = None
        for src in GRANT_SOURCES:
            if key.lower() == src.lower():
                found_src = src
                break

        if found_src:
            flush_project()
            current_project = {}
            save_source()
            current_src = found_src
            continue

        if current_src is None:
            continue

        # Нов проект в рамките на финансиращия?
        # Използваме конкретния списък за текущия финансиращ (dict, не общ list)
        src_project_starts = GRANT_PROJECT_STARTS.get(current_src, [])
        is_new_project = bool(src_project_starts) and key in src_project_starts
        if is_new_project and current_project:
            has_money = any(_parse_grant_eur(v) > 0 for v in current_project.values())
            if has_money:
                flush_project()
                current_project = {}

        # Записваме ключ-стойност
        if key and val:
            current_project[key] = val

    # Последния финансиращ
    flush_project()
    save_source()

    # Общата сума
    total = round(sum(d['total_eur'] for d in results.values()), 2)
    results['__total_eur__'] = total
    return results


def fetch_firm(eik, session, pbar=None):
    url=f'{BASE_URL}/Search?page=1&name_org={eik}'
    r=_safe_get(session,url,pbar)
    if r is None: return {'status':'error','msg':'не можа да се зареди'}
    soup=BeautifulSoup(r.text,'html.parser')
    bt=soup.get_text(separator='\n')
    eik_in=(f'ЕИК/ПИК: {eik}' in bt
            or bool(soup.find('a',href=re.compile(fr'name_org={eik}&')))
            or bool(soup.find('a',href=re.compile(fr'name_org={eik}$'))))
    if not eik_in:
        log(f'    ℹ partial match за {eik} → miss',GREY)
        return {'status':'miss'}
    name=None
    eik_link=soup.find('a',href=re.compile(fr'name_org={eik}[&$]'))
    if eik_link:
        td=eik_link.find_parent('td')
        if td:
            for b in td.find_all('b'):
                if 'Наименование' in b.get_text():
                    sib=b.next_sibling
                    if sib:
                        t=re.split(r'[\n\r]|<[a-z]',str(sib).strip().lstrip(':').strip())[0]
                        t=re.sub(r'\s+',' ',t).strip()
                        if t and len(t)>1 and not t.isdigit(): name=t
                    break
    if not name:
        pos=bt.find(f'ЕИК/ПИК: {eik}')
        if pos>=0:
            ctx=bt[max(0,pos-50):pos+400]
            m=re.search(r'Наименование[*\s:]+([^\n]+)',ctx)
            if m: name=re.sub(r'\s+',' ',m.group(1).strip().lstrip('*:').strip())
    if name and (name==eik or name.isdigit()): name=None
    tr=eik_link.find_parent('tr') if eik_link else None
    people=_extract_people(tr if tr else soup)

    # ── Финансирания ─────────────────────────────────────────────────────────
    # ВАЖНО: подаваме целия soup, не само tr.
    # Финансиранията са в TD[3] на таблицата, участниците в TD[2].
    # _extract_grants сам намира правилната TD чрез <b> тагове.
    grants_data = _extract_grants(soup)

    return {'status':'hit','name':name,'firm_status':detect_status(bt.lower()),
            'people':people,'grants':grants_data}

# ══════════════════════════════════════════════════════════════════════════════
# DATAFRAME ПОМОЩНИ ФУНКЦИИ
# ══════════════════════════════════════════════════════════════════════════════
def build_cols():
    c=['Фирма','ЕИК','Статус','Брой участници','Processed','Дубликат',
       # ── Финансирания ──────────────────────────────────────────────────────
       'Финансирания общо (€)',
       'Еврофондове (€)',             'Еврофондове бр. проекти',
       'Еразъм+ (€)',                 'Еразъм+ бр. проекти',
       'ДФЗ (€)',                     'ДФЗ бр. проекти',
       'Норвежи мех. (€)',            'Норвежи мех. бр. проекти',
       'Тръст соц. алт. (€)',         'Тръст соц. алт. бр. проекти',
       'Активни граждани (€)',        'Активни граждани бр. проекти',
       'Фонд. Лале (€)',              'Фонд. Лале бр. проекти',
       'Америка за България (€)',     'Америка за България бр. проекти',
       'Covid-19 фонд (€)',           'Covid-19 фонд бр. проекти',
       'Чарлз Мот (€)',               'Чарлз Мот бр. проекти',
    ]
    for i in range(1,MAX_PEOPLE+1):
        c+=[f'Участник {i} ime',f'Участник {i} ЕГН',f'Участник {i} person_id',
            f'Участник {i} роля',f'Участник {i} брой орг.',f'Участник {i} брой срещания']
    return c

ALL_COLS=build_cols()

# Mapping: финансиращ → (колона EUR, колона бр. проекти)
GRANT_COL_MAP = {
    'Еврофондове':                    ('Еврофондове (€)',          'Еврофондове бр. проекти'),
    'Еразъм+':                        ('Еразъм+ (€)',              'Еразъм+ бр. проекти'),
    'Държавен фонд "Земеделие"':      ('ДФЗ (€)',                  'ДФЗ бр. проекти'),
    'Норвежи финансов механизъм':     ('Норвежи мех. (€)',         'Норвежи мех. бр. проекти'),
    'Тръст за социална алтернатива':  ('Тръст соц. алт. (€)',      'Тръст соц. алт. бр. проекти'),
    'Фонд "Активни граждани"':        ('Активни граждани (€)',     'Активни граждани бр. проекти'),
    'Фондация "Лале"':                ('Фонд. Лале (€)',            'Фонд. Лале бр. проекти'),
    'Фондация "Америка за България"': ('Америка за България (€)',  'Америка за България бр. проекти'),
    'Фонд "Обединени срещу Covid-19"':('Covid-19 фонд (€)',        'Covid-19 фонд бр. проекти'),
    'Фондация "Чарлз Стюарт Мот"':   ('Чарлз Мот (€)',            'Чарлз Мот бр. проекти'),
}

def init_dtypes(df):
    sc=['Фирма','ЕИК','Статус','Дубликат']
    for i in range(1,MAX_PEOPLE+1):
        sc+=[f'Участник {i} ime',f'Участник {i} ЕГН',
             f'Участник {i} person_id',f'Участник {i} роля']
    for col in sc:
        if col in df.columns:
            df[col]=df[col].astype(object).where(df[col].notna(),None)
    return df

def count_people(row):
    return sum(bool(safe_str(row.get(f'Участник {i} ime'))) for i in range(1,MAX_PEOPLE+1))

def clear_people(df,idx):
    for i in range(1,MAX_PEOPLE+1):
        for s in ['ime','ЕГН','person_id','роля','брой орг.','брой срещания']:
            df.at[idx,f'Участник {i} {s}']=None

def write_people(df,idx,persons,pid_to_egn):
    for pos,p in enumerate(persons[:MAX_PEOPLE],1):
        df.at[idx,f'Участник {pos} ime']      =p['name']
        df.at[idx,f'Участник {pos} роля']     =p['role']
        df.at[idx,f'Участник {pos} брой орг.']=p['org_count']
        pid=p['person_id']
        df.at[idx,f'Участник {pos} person_id']=pid
        df.at[idx,f'Участник {pos} ЕГН']      =pid_to_egn.get(pid) if pid else None

def read_people(df, idx):
    """Изважда вече записаните участници от реда."""
    out = []
    for i in range(1, MAX_PEOPLE + 1):
        nm = safe_str(df.at[idx, f'Участник {i} ime'])
        if not nm:
            continue
        out.append({
            'name':      nm,
            'egn':       safe_str(df.at[idx, f'Участник {i} ЕГН']) or None,
            'person_id': safe_str(df.at[idx, f'Участник {i} person_id']) or None,
            'role':      safe_str(df.at[idx, f'Участник {i} роля']) or None,
            'org_count': df.at[idx, f'Участник {i} брой орг.'],
            'src':       'data.txt',
        })
    return out


def merge_people(df, idx, found, pid_to_egn, name_to_egn):
    """Слива намерените в gestapo лица със заварените от data.txt.

    Заварените идват от Сиела и носят ЕГН, но нямат person_id, роля и брой
    организации. Gestapo носи тях, но изписва имената другояче и не дава ЕГН.
    Съпоставяме по НОРМАЛИЗИРАНО име, за да получим пълния запис вместо да
    заменим единия с другия.

    Правила:
      • ЕГН от data.txt е водещо и никога не се презаписва
      • person_id, роля и брой организации идват от gestapo
      • лице само в data.txt се запазва (Сиела го е видяла, gestapo — не)
      • лице само в gestapo се добавя (исторически или по-нов участник)

    Връща (списък, брой слети, брой нови, брой само от data.txt).
    """
    existing = read_people(df, idx)
    by_norm, merged = {}, []
    for p in existing:
        by_norm[norm_name(p['name'])] = p
        merged.append(p)

    n_match = n_new = 0
    for g in found:
        k = norm_name(g['name'])
        pid = g.get('person_id')
        egn_by_name = name_to_egn.get(k)
        if pid and egn_by_name and pid not in pid_to_egn:
            pid_to_egn[pid] = egn_by_name

        if k in by_norm:
            p = by_norm[k]
            if pid:
                p['person_id'] = pid
            if g.get('role'):
                p['role'] = g['role']
            if g.get('org_count') is not None:
                p['org_count'] = g['org_count']
            if not p['egn']:
                p['egn'] = pid_to_egn.get(pid) or egn_by_name
            p['src'] = 'слят'
            n_match += 1
        else:
            p = {
                'name':      g['name'],
                'egn':       pid_to_egn.get(pid) or egn_by_name,
                'person_id': pid,
                'role':      g.get('role'),
                'org_count': g.get('org_count'),
                'src':       'gestapo',
            }
            by_norm[k] = p
            merged.append(p)
            n_new += 1

    n_only_old = sum(1 for p in merged if p['src'] == 'data.txt')

    clear_people(df, idx)
    for pos, p in enumerate(merged[:MAX_PEOPLE], 1):
        df.at[idx, f'Участник {pos} ime']       = p['name']
        df.at[idx, f'Участник {pos} роля']      = p['role']
        df.at[idx, f'Участник {pos} брой орг.'] = p['org_count']
        df.at[idx, f'Участник {pos} person_id'] = p['person_id']
        df.at[idx, f'Участник {pos} ЕГН']       = p['egn']

    return merged, n_match, n_new, n_only_old


def recalc_counts(df):
    pc=defaultdict(int); ec=defaultdict(int); nc=defaultdict(int)
    for _,row in df.iterrows():
        for i in range(1,MAX_PEOPLE+1):
            nm=safe_str(row.get(f'Участник {i} ime'))
            eg=safe_str(row.get(f'Участник {i} ЕГН'))
            pd_=safe_str(row.get(f'Участник {i} person_id'))
            if not nm: continue
            if pd_: pc[pd_]+=1
            if len(eg)==10 and eg.isdigit(): ec[eg]+=1
            nc[nm]+=1
    for idx,row in df.iterrows():
        for i in range(1,MAX_PEOPLE+1):
            nm=safe_str(row.get(f'Участник {i} ime'))
            eg=safe_str(row.get(f'Участник {i} ЕГН'))
            pd_=safe_str(row.get(f'Участник {i} person_id'))
            if not nm: continue
            if pd_: df.at[idx,f'Участник {i} брой срещания']=pc[pd_]
            elif len(eg)==10 and eg.isdigit(): df.at[idx,f'Участник {i} брой срещания']=ec[eg]
            else: df.at[idx,f'Участник {i} брой срещания']=nc.get(nm,1)
    df['Брой участници']=df.apply(
        lambda r:sum(bool(safe_str(r.get(f'Участник {i} ime'))) for i in range(1,MAX_PEOPLE+1)),axis=1)
    return df

# ══════════════════════════════════════════════════════════════════════════════
# ОСНОВНА ФУНКЦИЯ ЗА ОБРАБОТКА
# ══════════════════════════════════════════════════════════════════════════════
def process_df(df, temp_file, session, pid_to_egn, name_to_egn,
               phase_label, pbar_desc, collect_nested=False, existing_eiks=None):
    nested_firms=[]
    if existing_eiks is None:
        existing_eiks=set(df['ЕИК'].dropna().astype(str).tolist())
    pending=df[df['Processed']==0].index.tolist()
    pbar=tqdm(total=len(pending),desc=pbar_desc,ncols=100)
    counter=err=0

    for idx in pending:
        pbar.update(1)
        eik=safe_str(df.at[idx,'ЕИК'])
        if not eik or df.at[idx,'Processed']==1: continue
        orig_name=safe_str(df.at[idx,'Фирма'])
        orig_ppl=count_people(df.loc[idx])
        log(f'\n{"─"*60}',GREY)
        log(f'[{phase_label}] Обработвам: {orig_name}  (ЕИК={eik})',BOLD)

        res=fetch_firm(eik,session,pbar)

        if res['status']=='error':
            log_error(eik,res.get('msg','')); err+=1
            df.at[idx,'Processed']=1; df.at[idx,'Статус']='грешка при извличане'
            time.sleep(BASE_SLEEP); continue

        if res['status']=='miss':
            log_skip(eik,'не е намерен в gestapo.bg')
            df.at[idx,'Processed']=1; df.at[idx,'Статус']='не е намерен в gestapo'
            time.sleep(BASE_SLEEP); continue

        people=res['people']; grants=res['grants']
        pn=False
        if res.get('name'): df.at[idx,'Фирма']=res['name']
        else: pn=True

        df.at[idx,'Статус']=res['firm_status']
        grants_data = res['grants']
        # Финансирания общо
        total_grants = grants_data.get('__total_eur__', 0.0)
        df.at[idx,'Финансирания общо (€)'] = total_grants if total_grants > 0 else None
        # По финансиращ
        for src, (col_eur, col_cnt) in GRANT_COL_MAP.items():
            if src in grants_data:
                d = grants_data[src]
                df.at[idx, col_eur] = d['total_eur'] if d['total_eur'] > 0 else None
                df.at[idx, col_cnt] = d['count']
            else:
                df.at[idx, col_eur] = None
                df.at[idx, col_cnt] = None

        pp=False
        persons=[p for p in people if not p['is_firm']]
        # Сливаме, а не заместваме: заварените от data.txt носят ЕГН, което
        # gestapo не дава, а gestapo носи person_id и роля, които Сиела не дава.
        merged,n_match,n_new,n_only=merge_people(
            df,idx,persons,pid_to_egn,name_to_egn)
        df.at[idx,'Брой участници']=len(merged)
        if not persons and orig_ppl>0:
            pp=True
        for pos,p in enumerate(merged[:MAX_PEOPLE],1):
            log_person(pos,p['name'],p['role'],p['person_id'],
                       p['egn'],p['org_count'])
        if n_match or n_new or n_only:
            log(f'    Участници: {n_match} слети · {n_new} нови от gestapo · '
                f'{n_only} само от data.txt',GREY)
        if len(merged)>MAX_PEOPLE:
            log(f'    ⚠ {len(merged)} участника, записват се първите '
                f'{MAX_PEOPLE} (MAX_PEOPLE)',YELLOW)

        df.at[idx,'Processed']=1
        log_firm(eik,safe_str(df.at[idx,'Фирма']) or orig_name,
                 res['firm_status'],
                 int(df.at[idx,'Брой участници'] or 0),
                 phase_label,pn,pp)
        log_grants(grants_data)

        # Вложени фирми само в Цикъл 1
        if collect_nested:
            nested=[p for p in people if p['is_firm']]
            added=0
            for p in nested:
                feik=p['firm_eik']; fname=p['name']
                if not feik or feik in existing_eiks: continue
                if is_institution(fname,feik):
                    log(f'  🏛 Пропусната институция: {fname} ({feik})',GREY); continue
                if added>=MAX_NESTED_PER_FIRM:
                    log(f'  ⛔ Лимит {MAX_NESTED_PER_FIRM} → {len(nested)-added} пропуснати',YELLOW); break
                nested_firms.append({'Фирма':fname,'ЕИК':feik,'Родител ЕИК':eik})
                existing_eiks.add(feik); added+=1
                log(f'  ➕ ШАПКА: {fname} ({feik})',MAGENTA)

        counter+=1
        # JSONL temp файл → след ВСЯКА фирма (бърз, защита от загуба)
        df.to_json(temp_file, orient='records', lines=True, force_ascii=False)
        # Excel autosave → на всеки AUTOSAVE_N фирми (по-бавен)
        if counter % AUTOSAVE_N == 0:
            df.to_excel(temp_file.replace('.jsonl', '_autosave.xlsx'),
                        index=False, engine='openpyxl')
            log(f'  💾 AUTOSAVE [{phase_label}]: {counter}/{len(pending)}', GREEN+BOLD)
        time.sleep(BASE_SLEEP)

    pbar.close()
    df.to_json(temp_file,orient='records',lines=True,force_ascii=False)
    log(f'  [{phase_label}] Готово: {counter} обработени, {err} грешки',GREEN+BOLD)
    return df,nested_firms

# ══════════════════════════════════════════════════════════════════════════════
# СТАРТ
# ══════════════════════════════════════════════════════════════════════════════
log_section('ОПГ СКРИПТ – GESTAPO ВЕРСИЯ 2  [build 2026-07-10-grants-fix]')
log(f'Старт: {datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}',BOLD)
os.makedirs(TEMP_FOLDER,exist_ok=True)

name_to_egn={}; pid_to_egn={}

# ══════════════════════════════════════════════════════════════════════════════
# ЗАРЕЖДАНЕ
# ══════════════════════════════════════════════════════════════════════════════
if os.path.exists(TEMP_MAIN):
    log('ОТКРИТ temp_processing.jsonl → ПРОДЪЛЖАВАМ ОСНОВНИЯ ЦИКЪЛ',GREEN+BOLD)
    with open(TEMP_MAIN,'r',encoding='utf-8') as f:
        records=[json.loads(line) for line in f if line.strip()]
    df_main=pd.DataFrame(records)
    for col in ALL_COLS:
        if col not in df_main.columns: df_main[col]=None
    df_main=init_dtypes(df_main)
else:
    log('НОВА ЗАДАЧА – ПАРСИРАМ data.txt',YELLOW+BOLD)
    with open(INPUT_FILE,'r',encoding='utf-8') as f:
        raw_lines=[l.strip() for l in f if l.strip()]
    egn_by_name=defaultdict(set); firms_ordered={}
    eik_seen=defaultdict(int); cur_eik=None
    dup_people=0
    for line in tqdm(raw_lines,desc='Парсване data.txt',ncols=100):
        if em:=re.search(r'ЕИК[ :]*([0-9]{9,})',line):
            cur_eik=em.group(1); eik_seen[cur_eik]+=1
            fn=clean_firm_name(re.split(r',?\s*ЕИК[ :]',line)[0])
            st='развиващ дейност'
            for k,v in STATUS_MAP.items():
                if k in line.lower(): st=v; break
            if cur_eik not in firms_ordered:
                firms_ordered[cur_eik]={'name':fn,'status':st,'people':{}}
            else:
                cur=firms_ordered[cur_eik]
                if len(fn)>len(cur['name']): cur['name']=fn
                # Ако по-късна справка показва заличаване или ликвидация,
                # то е по-новото състояние и трябва да замени неутралното.
                if st!='развиващ дейност' and cur['status']=='развиващ дейност':
                    cur['status']=st
            continue
        if cur_eik and (em:=re.search(r'ЕГН[ :]*([0-9]{10})',line)):
            egn=em.group(1); nm=re.split(r',?\s*ЕГН[ :]',line)[0].strip()
            # Ключът е ЕГН, не двойката (ЕГН, име). При обединени справки
            # едно и също лице се среща с различно изписване и по двойката
            # заемаше по няколко слота в една фирма.
            ppl_map=firms_ordered[cur_eik]['people']
            if egn in ppl_map: dup_people+=1
            else: ppl_map[egn]=' '.join(nm.split())
            egn_by_name[norm_name(nm)].add(egn)
    # Ключът е нормализираното име, за да съвпада и когато gestapo го
    # изпише другояче. Имена с повече от едно ЕГН се пропускат — там
    # съвпадението е двусмислено и по-добре да няма ЕГН, отколкото грешно.
    for nm,egns in egn_by_name.items():
        if len(egns)==1: name_to_egn[norm_name(nm)]=list(egns)[0]
    _blocks=sum(eik_seen.values())
    _uniq=len(firms_ordered)
    _rep=sum(1 for c in eik_seen.values() if c>1)
    _saved=_blocks-_uniq
    log('',RESET)
    log('ОБЕДИНЯВАНЕ НА ПОВТОРЕНИЯТА',CYAN+BOLD)
    log(f'  Блокове в data.txt      : {_blocks:,}',GREY)
    log(f'  Отхвърлени повторения   : {_saved:,}',
        YELLOW if _saved else GREY)
    log(f'  УНИКАЛНИ ФИРМИ          : {_uniq:,}',GREEN+BOLD)
    log(f'  → толкова заявки ще се направят, повторенията НЕ се проверяват',
        GREEN)
    if _rep:
        log(f'  ({_rep:,} фирми се срещат по повече от веднъж)',GREY)
    if dup_people:
        log(f'  Отхвърлени записи за лица: {dup_people:,} '
            f'(вече присъстват в същата фирма)',YELLOW)
    log('  Повторенията са нормални при обединени справки до 4-то ниво.',GREY)
    log('',RESET)

    records=[]
    for eik,data in firms_ordered.items():
        ppl=list(data['people'].items()); is_dup='ДА' if eik_seen[eik]>1 else None
        # ВСИЧКИ фирми тръгват необработени. Преди тук се маркираха като
        # готови онези, които вече имат участници от data.txt — заради което
        # те никога не минаваха през gestapo и оставаха БЕЗ данни за
        # финансирания, без person_id, без роли и без исторически участници.
        # Дубликатите по ЕИК вече са слети в един ред от firms_ordered, така
        # че флагът е само информативен и също не бива да спира обработката.
        row={'Фирма':data['name'],'ЕИК':eik,'Статус':data['status'],
             'Брой участници':len(ppl),
             'Processed':0,
             'Дубликат':is_dup,'Финансирания':None}
        for i,(egn,nm) in enumerate(ppl[:MAX_PEOPLE]):
            row[f'Участник {i+1} ime']=nm; row[f'Участник {i+1} ЕГН']=egn
            row[f'Участник {i+1} person_id']=None; row[f'Участник {i+1} роля']=None
            row[f'Участник {i+1} брой орг.']=None; row[f'Участник {i+1} брой срещания']=0
        records.append(row)
    df_main=pd.DataFrame(records)
    df_main=df_main.reindex(columns=ALL_COLS).sort_values('Фирма').reset_index(drop=True)
    df_main=init_dtypes(df_main)
    df_main.to_json(TEMP_MAIN,orient='records',lines=True,force_ascii=False)
    with open(EGN_LOOKUP,'w',encoding='utf-8') as f: json.dump(name_to_egn,f,ensure_ascii=False)
    log(f'Намерени {len(firms_ordered)} фирми',CYAN)

if os.path.exists(EGN_LOOKUP):
    with open(EGN_LOOKUP,'r',encoding='utf-8') as f: _raw=json.load(f)
    # Файловете от по-стари пускания са с ненормализирани ключове
    name_to_egn={norm_name(k):v for k,v in _raw.items()}

for _,row in df_main.iterrows():
    for i in range(1,MAX_PEOPLE+1):
        pid=safe_str(row.get(f'Участник {i} person_id'))
        egn=safe_str(row.get(f'Участник {i} ЕГН'))
        if pid and len(egn)==10 and egn.isdigit(): pid_to_egn[pid]=egn

# ── Миграция от по-стари пускания ────────────────────────────────────────────
# По-старата логика маркираше като готови фирмите, които вече имат участници
# от data.txt, и те никога не минаваха през gestapo. При продължаване от
# temp файл тази маркировка оцелява. Разпознаваме такива редове по това, че
# са „готови", но нямат нито person_id, нито данни за финансирания, и ги
# връщаме за обработка.
def _never_fetched(row):
    if row.get('Processed') != 1:
        return False
    if pd.notna(row.get('Финансирания общо (€)')):
        return False
    for i in range(1, MAX_PEOPLE + 1):
        if safe_str(row.get(f'Участник {i} person_id')):
            return False
    return True

_stale = [i for i, r in df_main.iterrows() if _never_fetched(r)]
if _stale:
    df_main.loc[_stale, 'Processed'] = 0
    log(f'МИГРАЦИЯ: {len(_stale):,} фирми са били маркирани като готови, '
        f'без да са проверявани.', YELLOW + BOLD)
    log('  Връщам ги за обработка — от тях идват данните за финансирания.',
        GREY)

log_stats(df_main,'ОСНОВЕН ЦИКЪЛ')

# ══════════════════════════════════════════════════════════════════════════════
# ЦИКЪЛ 1 – ОСНОВЕН
# ══════════════════════════════════════════════════════════════════════════════
main_done=int((df_main['Processed']==1).sum())==len(df_main)

if main_done:
    log_phase('ЦИКЪЛ 1 ВЕЧЕ ЗАВЪРШЕН')
    nested_list=[]
    if os.path.exists(TEMP_SHAPKA):
        with open(TEMP_SHAPKA,'r',encoding='utf-8') as f:
            nested_list=[json.loads(line) for line in f if line.strip()]
        log(f'Намерени {len(nested_list)} вложени фирми за шапката',CYAN)
    # Ако opg.data.xlsx не е записан (прекъсване) → записваме сега
    if not os.path.exists(MAIN_OUTPUT):
        log('opg.data.xlsx липсва → записвам сега...',YELLOW+BOLD)
        df_main=recalc_counts(df_main)
        df_main.to_excel(MAIN_OUTPUT,index=False,engine='openpyxl')
        log(f'  ✔ {MAIN_OUTPUT}',GREEN+BOLD)
else:
    log_phase('ЦИКЪЛ 1 – ОБРАБОТКА НА ОСНОВНИТЕ ФИРМИ')
    session=requests.Session()
    all_eiks=set(df_main['ЕИК'].dropna().astype(str).tolist())
    df_main,nested_list=process_df(
        df_main,TEMP_MAIN,session,pid_to_egn,name_to_egn,
        phase_label='ОСНОВЕН',pbar_desc='Цикъл 1 – основни фирми',
        collect_nested=True,existing_eiks=all_eiks)

    log_phase('ЦИКЪЛ 1 ЗАВЪРШЕН → ЗАПИСВАМ opg.data.xlsx')
    df_main=recalc_counts(df_main)
    df_main.to_excel(MAIN_OUTPUT,index=False,engine='openpyxl')
    log(f'  ✔ {MAIN_OUTPUT}  ({len(df_main)} фирми)',GREEN+BOLD)

    ts=datetime.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    shutil.copy(TEMP_MAIN,os.path.join(TEMP_FOLDER,f'temp_processing_{ts}.jsonl'))

    with open(TEMP_SHAPKA,'w',encoding='utf-8') as f:
        for item in nested_list: f.write(json.dumps(item,ensure_ascii=False)+'\n')
    log(f'  💾 {len(nested_list)} вложени фирми → temp_shapka.jsonl',CYAN)

# ══════════════════════════════════════════════════════════════════════════════
# ЦИКЪЛ 2 – ШАПКА
# ══════════════════════════════════════════════════════════════════════════════
if not nested_list:
    log('  ℹ Няма вложени фирми → края',CYAN)
else:
    log_phase(f'ЦИКЪЛ 2 – ШАПКА ({len(nested_list)} фирми) → shapka.xlsx')
    shapka_temp=TEMP_SHAPKA.replace('.jsonl','_processed.jsonl')

    if os.path.exists(shapka_temp):
        log('ОТКРИТ temp_shapka_processed.jsonl → ПРОДЪЛЖАВАМ',GREEN+BOLD)
        with open(shapka_temp,'r',encoding='utf-8') as f:
            sh_rec=[json.loads(line) for line in f if line.strip()]
        df_shapka=pd.DataFrame(sh_rec)
        for col in ALL_COLS+['Родител ЕИК']:
            if col not in df_shapka.columns: df_shapka[col]=None
        df_shapka=init_dtypes(df_shapka)
    else:
        sh_rec=[]; known=set(df_main['ЕИК'].dropna().astype(str).tolist())
        for item in nested_list:
            feik=item.get('ЕИК','')
            if feik in known: log_skip(feik,'вече е в основния файл'); continue
            known.add(feik)
            row={col:None for col in ALL_COLS}
            row.update({'Фирма':item.get('Фирма',''),'ЕИК':feik,
                        'Статус':'вложена – предстои проверка',
                        'Брой участници':0,'Processed':0,
                        'Дубликат':None,'Финансирания':None,
                        'Родител ЕИК':item.get('Родител ЕИК','')})
            sh_rec.append(row)
        df_shapka=pd.DataFrame(sh_rec)
        if 'Родител ЕИК' not in df_shapka.columns: df_shapka['Родител ЕИК']=None
        df_shapka=init_dtypes(df_shapka)
        df_shapka.to_json(shapka_temp,orient='records',lines=True,force_ascii=False)
        log(f'  Инициализирани {len(df_shapka)} фирми за шапката',CYAN)

    log_stats(df_shapka,'ШАПКА')

    if 'session' not in dir() or not hasattr(session,'get'):
        session=requests.Session()

    df_shapka,_=process_df(
        df_shapka,shapka_temp,session,pid_to_egn,name_to_egn,
        phase_label='ШАПКА',pbar_desc='Цикъл 2 – шапка',
        collect_nested=False)

    log_phase('ЦИКЪЛ 2 ЗАВЪРШЕН → ЗАПИСВАМ shapka.xlsx')
    df_shapka=recalc_counts(df_shapka)
    df_shapka.to_excel(SHAPKA_OUTPUT,index=False,engine='openpyxl')
    log(f'  ✔ {SHAPKA_OUTPUT}  ({len(df_shapka)} фирми)',GREEN+BOLD)

    ts=datetime.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    shutil.copy(shapka_temp,os.path.join(TEMP_FOLDER,f'temp_shapka_processed_{ts}.jsonl'))

# ══════════════════════════════════════════════════════════════════════════════
# ФИНАЛЕН ОТЧЕТ
# ══════════════════════════════════════════════════════════════════════════════
_log_fh.close()
log_section('100% ГОТОВО!')
log(f'  Основен файл : {MAIN_OUTPUT}  ({len(df_main)} фирми)',BOLD)
if nested_list:
    log(f'  Шапка        : {SHAPKA_OUTPUT}',BOLD)
log(f'  Лог          : {LOG_FILE}',GREY)
