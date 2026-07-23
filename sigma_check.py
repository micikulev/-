# -*- coding: utf-8 -*-
"""
SIGMA ПРОВЕРКА НА ОБЩЕСТВЕНИ ПОРЪЧКИ – ВЕРСИЯ 3 (SELENIUM)
═══════════════════════════════════════════════════════════════════════════════
sigma.midt.bg блокира requests с HTTP 403.
Версия 3 използва Selenium (headless Chrome) — същия подход като opg_gestapo.py.

КОЛОНИ:
  • SIGMA участие          – ДА / НЕ
  • SIGMA обща сума (€)    – общо спечелено в евро (число)
  • SIGMA брой договори
  • SIGMA брой институции
  • SIGMA основен сектор
  • SIGMA период
  • SIGMA линк

ЗАЩИТА:
  • Rate-limit loop: изчаква 30 мин и проверява пак автоматично
  • Autosave на всеки AUTOSAVE_N фирми → .jsonl
  • Възобновяване при прекъсване (temp_sigma.jsonl)
  • driver.quit() в try/finally
═══════════════════════════════════════════════════════════════════════════════
"""

import re, os, json, time, datetime, shutil
import pandas as pd
from bs4 import BeautifulSoup
from tqdm import tqdm
from openpyxl import load_workbook
from openpyxl.styles import PatternFill, Font, Alignment, Border, Side
from openpyxl.utils import get_column_letter

from selenium import webdriver
from selenium.webdriver.chrome.service import Service
from selenium.webdriver.chrome.options import Options
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
from webdriver_manager.chrome import ChromeDriverManager

# ══════════════════════════════════════════════════════════════════════════════
# КОНФИГУРАЦИЯ
# ══════════════════════════════════════════════════════════════════════════════
BASE_DIR      = r'C:\python apps\opg filter'
INPUT_XLSX    = os.path.join(BASE_DIR, 'opg.data.xlsx')
OUTPUT_XLSX   = os.path.join(BASE_DIR, 'opg.data.SIGMA.xlsx')
TEMP_OUTPUT   = os.path.join(BASE_DIR, 'temp_sigma.jsonl')
TEMP_FOLDER   = os.path.join(BASE_DIR, 'temp')
LOG_FILE      = os.path.join(BASE_DIR, 'sigma_run.log')

BASE_URL      = 'https://sigma.midt.bg'
PAGE_TIMEOUT  = 20      # секунди за зареждане на страница
SLEEP_OK      = 2.0     # пауза при успех
SLEEP_ERR     = 5.0     # пауза при грешка
RATE_WAIT     = 30 * 60 # изчакване при блокиране (30 мин)
RATE_CHECK    = 60      # проверка на всеки 60 сек
AUTOSAVE_N    = 50

COLOR_YES     = 'CCEBFF'
COLOR_NO      = 'F2F2F2'
COLOR_ERR     = 'FFF3CC'
COLOR_HDR_NEW = '1F4E79'
COLOR_HDR_FNT = 'FFFFFF'

NEW_COLS = [
    'SIGMA участие', 'SIGMA обща сума (€)', 'SIGMA брой договори',
    'SIGMA брой институции', 'SIGMA основен сектор', 'SIGMA период', 'SIGMA линк',
]

# ══════════════════════════════════════════════════════════════════════════════
# LOGGING
# ══════════════════════════════════════════════════════════════════════════════
RESET="\033[0m"; BOLD="\033[1m"; RED="\033[91m"; GREEN="\033[92m"
YELLOW="\033[93m"; CYAN="\033[96m"; GREY="\033[90m"

_log_fh = open(LOG_FILE, 'a', encoding='utf-8')

def log(msg, color=RESET, prefix=''):
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    print(f'{GREY}[{ts}]{RESET} {color}{prefix}{msg}{RESET}')
    _log_fh.write(f'[{ts}] {prefix}{msg}\n')
    _log_fh.flush()

def log_section(t):
    s='═'*70; log(s,CYAN); log(f'  {t}',CYAN+BOLD); log(s,CYAN)

def log_hit(eik, name, total, contracts, institutions, sector, period, url):
    log(f'✔ ЕИК={eik}  {name[:50]}', GREEN+BOLD)
    total_str = f'{total:,.0f} €' if isinstance(total,(int,float)) else str(total)
    log(f'    💰 {total_str}  📄 {contracts} договора  🏛 {institutions} институции', CYAN)
    if sector: log(f'    Сектор: {sector[:60]}', GREY)
    if period: log(f'    Период: {period}', GREY)
    log(f'    🔗 {url}', GREY)

def log_miss(eik, name):
    log(f'— ЕИК={eik}  {name[:50]}  → няма поръчки', GREY)

def log_err(eik, err):
    log(f'✖ ЕИК={eik}  ГРЕШКА: {err}', RED)

def log_rate_limit():
    log('', RED)
    log('  ⛔  RATE LIMIT – изчакване 30 мин', RED+BOLD)
    log('', RED)

def log_stats(hits, misses, errors, total):
    log_section('СТАТИСТИКИ')
    log(f'  С поръчки  : {hits}  ({hits/max(total,1)*100:.1f}%)', GREEN)
    log(f'  Без поръчки: {misses}', GREY)
    log(f'  Грешки     : {errors}', RED if errors else GREY)
    log(f'  Обработени : {hits+misses+errors}/{total}', BOLD)

# ══════════════════════════════════════════════════════════════════════════════
# SELENIUM
# ══════════════════════════════════════════════════════════════════════════════
def build_driver():
    opts = Options()
    opts.add_argument('--headless=new')
    opts.add_argument('--no-sandbox')
    opts.add_argument('--disable-dev-shm-usage')
    opts.add_argument('--disable-gpu')
    opts.add_argument('--disable-images')
    opts.add_argument('--window-size=1920,1080')
    opts.add_argument('--lang=bg-BG')
    opts.add_argument('--log-level=3')
    opts.add_argument('--disable-blink-features=AutomationControlled')
    opts.add_experimental_option('excludeSwitches', ['enable-logging'])
    opts.add_experimental_option('useAutomationExtension', False)
    opts.add_experimental_option('prefs', {
        'intl.accept_languages': 'bg,bg-BG',
        'profile.default_content_setting_values.images': 2,
    })
    driver = webdriver.Chrome(
        service=Service(ChromeDriverManager().install()), options=opts
    )
    driver.execute_cdp_cmd('Page.addScriptToEvaluateOnNewDocument', {
        'source': "Object.defineProperty(navigator, 'webdriver', {get: () => false});"
    })
    return driver

# ══════════════════════════════════════════════════════════════════════════════
# ПАРСВАНЕ
# ══════════════════════════════════════════════════════════════════════════════
def _parse_amount(text):
    if not text: return None
    text = text.replace('\xa0', ' ').strip()
    m = re.search(r'([\d\s,.]+)\s*(млн|хил|млрд)?\.?\s*€', text, re.IGNORECASE)
    if not m: return None
    num_str = m.group(1).replace(' ', '').replace(',', '.')
    unit = (m.group(2) or '').lower()
    try: num = float(num_str)
    except: return None
    if 'млрд' in unit: return round(num * 1_000_000_000, 2)
    if 'млн'  in unit: return round(num * 1_000_000, 2)
    if 'хил'  in unit: return round(num * 1_000, 2)
    return round(num, 2)


def _is_rate_limited(text):
    """Засича блокиране по текст на страницата."""
    indicators = [
        'Too Many Requests', 'temporarily blocked',
        'rate limit', 'Access Denied', 'Forbidden',
    ]
    head = text[:3000].lower()
    return any(ind.lower() in head for ind in indicators)


def fetch_sigma(driver, eik, pbar=None):
    """
    Зарежда sigma.midt.bg/companies/{eik} с Selenium.
    Връща dict: status='hit'|'miss'|'error'
    """
    url = f'{BASE_URL}/companies/{eik}'
    try:
        driver.get(url)
        WebDriverWait(driver, PAGE_TIMEOUT).until(
            EC.presence_of_element_located((By.TAG_NAME, 'body'))
        )
        time.sleep(1.5)  # изчакваме JS рендериране

        page_source = driver.page_source
        soup = BeautifulSoup(page_source, 'html.parser')
        body_text = soup.get_text(separator='\n')

        # Rate limit засичане
        if _is_rate_limited(body_text):
            log_rate_limit()
            if pbar: pbar.set_description('⛔ RATE LIMIT – изчакване...')
            waited = 0
            while True:
                time.sleep(RATE_CHECK)
                waited += RATE_CHECK
                log(f'  ⏳ Изчакал {waited//60} мин...', YELLOW)
                try:
                    driver.get(f'{BASE_URL}/companies/131279951')
                    WebDriverWait(driver, 10).until(
                        EC.presence_of_element_located((By.TAG_NAME, 'body'))
                    )
                    time.sleep(2)
                    test_text = BeautifulSoup(driver.page_source, 'html.parser').get_text()
                    if not _is_rate_limited(test_text) and 'РОШ' in test_text:
                        log('  ✔ Достъпът е възстановен!', GREEN+BOLD)
                        if pbar: pbar.set_description('SIGMA проверка')
                        break
                except Exception:
                    pass
            # Правим оригиналната заявка отново
            driver.get(url)
            WebDriverWait(driver, PAGE_TIMEOUT).until(
                EC.presence_of_element_located((By.TAG_NAME, 'body'))
            )
            time.sleep(1.5)
            soup = BeautifulSoup(driver.page_source, 'html.parser')
            body_text = soup.get_text(separator='\n')

        # 404 / не е намерена
        if ('Нищо не намерихме' in body_text
                or 'няма данни' in body_text.lower()
                or driver.current_url.rstrip('/') == f'{BASE_URL}/companies'):
            return {'status': 'miss'}

        # Проверяваме дали страницата е на фирмата (съдържа ЕИК-а)
        if eik not in body_text:
            return {'status': 'miss'}

        # ── Парсване по редове ────────────────────────────────────────
        lines = [l.strip() for l in body_text.split('\n') if l.strip()]

        def get_next(keyword):
            kw = keyword.lower()
            # Точно съвпадение първо
            for i, line in enumerate(lines):
                if line.strip().lower() == kw:
                    if i + 1 < len(lines): return lines[i + 1]
            # Частично
            for i, line in enumerate(lines):
                if kw in line.lower():
                    if i + 1 < len(lines): return lines[i + 1]
            return None

        # Обща сума
        total_eur = _parse_amount(get_next('Общо спечелено'))
        if total_eur is None:
            for line in lines:
                if '€' in line and re.search(r'\d', line):
                    val = _parse_amount(line)
                    if val and val > 0:
                        total_eur = val
                        break

        # Брой договори
        contracts = None
        raw_c = get_next('Брой договори')
        if raw_c:
            m = re.search(r'\d+', raw_c)
            if m: contracts = int(m.group())
        if contracts is None:
            m = re.search(r'(\d+)\s+договор', body_text)
            if m: contracts = int(m.group(1))

        # Институции
        institutions = None
        raw_i = get_next('Институции платци')
        if raw_i:
            m = re.search(r'\d+', raw_i)
            if m: institutions = int(m.group())

        # Сектор
        sector = ''
        raw_s = get_next('Основен сектор')
        if raw_s:
            sector = re.sub(r'\s*\(CPV[^)]*\).*$', '', raw_s).strip()
            sector = re.sub(r'\s*\d+%.*$', '', sector).strip()

        # Период
        period = ''
        raw_p = get_next('Период')
        if raw_p: period = raw_p.strip()
        if not period:
            m = re.search(r'[а-я]+ \d{4}\s*[—–-]\s*[а-я]+ \d{4}', body_text, re.IGNORECASE)
            if m: period = m.group()

        return {
            'status': 'hit',
            'total_eur': total_eur,
            'contracts': contracts,
            'institutions': institutions,
            'sector': sector,
            'period': period,
            'url': url,
        }

    except Exception as e:
        return {'status': 'error', 'msg': str(e)}


# ══════════════════════════════════════════════════════════════════════════════
# ЗАРЕЖДАНЕ / ВЪЗОБНОВЯВАНЕ
# ══════════════════════════════════════════════════════════════════════════════
log_section('SIGMA ПРОВЕРКА – СТАРТ (SELENIUM)')
log(f'Старт: {datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}', BOLD)

if os.path.exists(TEMP_OUTPUT):
    log('ОТКРИТ temp_sigma.jsonl → ПРОДЪЛЖАВАМ СТАРАТА ЗАДАЧА', GREEN+BOLD)
    with open(TEMP_OUTPUT, 'r', encoding='utf-8') as f:
        records = [json.loads(line) for line in f if line.strip()]
    df = pd.DataFrame(records)
    for col in NEW_COLS:
        if col not in df.columns:
            df[col] = None
    # Повторна обработка на 'ДА' записи с None сума (от стара версия)
    bad_mask = (df['SIGMA участие'] == 'ДА') & (df['SIGMA обща сума (€)'].isna())
    if bad_mask.sum() > 0:
        log(f'  ⚠ Намерени {bad_mask.sum()} записа с ДА но без сума → ще се обработят отново', YELLOW)
        df.loc[bad_mask, 'SIGMA участие'] = None
    log(f'Заредени {len(df)} фирми. Непроверени: {df["SIGMA участие"].isna().sum()}', CYAN)
else:
    log(f'Зареждане на {INPUT_XLSX} ...', YELLOW+BOLD)
    df = pd.read_excel(INPUT_XLSX, dtype={'ЕИК': str}, engine='openpyxl')
    df['ЕИК'] = df['ЕИК'].astype(str).str.strip().str.replace(r'\.0$', '', regex=True)
    for col in NEW_COLS:
        df[col] = None
    log(f'Заредени {len(df):,} фирми за проверка', CYAN)
    df.to_json(TEMP_OUTPUT, orient='records', lines=True, force_ascii=False)

# ══════════════════════════════════════════════════════════════════════════════
# ОБРАБОТКА
# ══════════════════════════════════════════════════════════════════════════════
pending_idxs  = df[df['SIGMA участие'].isna()].index.tolist()
total_pending = len(pending_idxs)
log(f'\nЗа проверка: {total_pending} фирми', BOLD+CYAN)

hits = misses = errors = done = 0
driver = build_driver()
pbar = tqdm(total=total_pending, desc='SIGMA проверка', ncols=100)

try:
    for idx in pending_idxs:
        eik  = str(df.at[idx, 'ЕИК']).strip()
        name = str(df.at[idx, 'Фирма'] or '').strip()

        if not eik or eik in ('nan', '', 'None'):
            df.at[idx, 'SIGMA участие'] = 'НЯМА ЕИК'
            pbar.update(1)
            continue

        result = fetch_sigma(driver, eik, pbar)

        if result['status'] == 'miss':
            df.at[idx, 'SIGMA участие'] = 'НЕ'
            df.at[idx, 'SIGMA линк']    = f'{BASE_URL}/search?q={eik}'
            log_miss(eik, name)
            misses += 1

        elif result['status'] == 'hit':
            df.at[idx, 'SIGMA участие']          = 'ДА'
            df.at[idx, 'SIGMA обща сума (€)']    = result.get('total_eur')
            df.at[idx, 'SIGMA брой договори']    = result.get('contracts')
            df.at[idx, 'SIGMA брой институции']  = result.get('institutions')
            df.at[idx, 'SIGMA основен сектор']   = result.get('sector', '')
            df.at[idx, 'SIGMA период']           = result.get('period', '')
            df.at[idx, 'SIGMA линк']             = result.get('url', '')
            log_hit(eik, name,
                    result.get('total_eur'), result.get('contracts','?'),
                    result.get('institutions','?'), result.get('sector',''),
                    result.get('period',''), result.get('url',''))
            hits += 1

        else:
            msg = result.get('msg', '')
            log_err(eik, msg)
            errors += 1
            df.at[idx, 'SIGMA участие'] = f'ГРЕШКА: {msg[:80]}'
            df.at[idx, 'SIGMA линк']    = f'{BASE_URL}/companies/{eik}'

        done += 1
        pbar.update(1)

        if done % AUTOSAVE_N == 0:
            df.to_json(TEMP_OUTPUT, orient='records', lines=True, force_ascii=False)
            log(f'  💾 AUTOSAVE: {done}/{total_pending}', GREEN)
            log_stats(hits, misses, errors, done)

        time.sleep(SLEEP_OK)

finally:
    pbar.close()
    log('\n⏹ Затваряне на браузъра...', YELLOW)
    try:
        driver.quit()
        log('  Браузърът е затворен.', GREEN)
    except Exception as e:
        log(f'  Грешка при затваряне: {e}', RED)

df.to_json(TEMP_OUTPUT, orient='records', lines=True, force_ascii=False)

# ══════════════════════════════════════════════════════════════════════════════
# EXCEL С ФОРМАТИРАНЕ
# ══════════════════════════════════════════════════════════════════════════════
log_section('ЗАПИС НА EXCEL')
log(f'Записване в {OUTPUT_XLSX} ...', BOLD)

df.to_excel(OUTPUT_XLSX, index=False, engine='openpyxl')
wb = load_workbook(OUTPUT_XLSX)
ws = wb.active
hdr = [cell.value for cell in ws[1]]

def gc(name):
    try: return hdr.index(name) + 1
    except: return None

ci = {col: gc(col) for col in NEW_COLS if gc(col)}

fill_yes = PatternFill('solid', start_color=COLOR_YES)
fill_no  = PatternFill('solid', start_color=COLOR_NO)
fill_err = PatternFill('solid', start_color=COLOR_ERR)
fill_hdr = PatternFill('solid', start_color=COLOR_HDR_NEW)
fh  = Font(bold=True, color=COLOR_HDR_FNT, name='Calibri', size=10)
fy  = Font(bold=True, color='0070C0', name='Calibri', size=10)
fn_ = Font(color='666666', name='Calibri', size=10)
fn  = Font(name='Calibri', size=10)
ac  = Alignment(horizontal='center', vertical='center')
al  = Alignment(horizontal='left',   vertical='center')
ar  = Alignment(horizontal='right',  vertical='center')
thin = Border(left=Side(style='thin'), right=Side(style='thin'),
              top=Side(style='thin'),  bottom=Side(style='thin'))

widths = {
    'SIGMA участие': 16, 'SIGMA обща сума (€)': 20, 'SIGMA брой договори': 18,
    'SIGMA брой институции': 20, 'SIGMA основен сектор': 35,
    'SIGMA период': 22, 'SIGMA линк': 45,
}
for col_name, col_i in ci.items():
    c = ws.cell(row=1, column=col_i)
    c.fill = fill_hdr; c.font = fh; c.alignment = ac
    ws.column_dimensions[get_column_letter(col_i)].width = widths.get(col_name, 20)

for ri in range(2, ws.max_row + 1):
    sc_i = ci.get('SIGMA участие')
    if not sc_i: continue
    sc = ws.cell(row=ri, column=sc_i); st = sc.value
    if st == 'ДА':   rf = fill_yes; sc.font = fy
    elif st == 'НЕ': rf = fill_no;  sc.font = fn_
    else:            rf = fill_err; sc.font = fn
    sc.alignment = ac
    for col_name, col_i in ci.items():
        c = ws.cell(row=ri, column=col_i)
        c.fill = rf; c.border = thin
        if col_name == 'SIGMA участие':
            # Задаваме шрифта директно, не копираме StyleProxy
            if st == 'ДА':   c.font = fy
            elif st == 'НЕ': c.font = fn_
            else:            c.font = fn
            c.alignment = ac
        elif col_name == 'SIGMA обща сума (€)':
            c.alignment = ar; c.font = fn
            if isinstance(c.value, (int, float)): c.number_format = '#,##0.00'
        elif col_name in ('SIGMA брой договори', 'SIGMA брой институции'):
            c.alignment = ac; c.font = fn
        else:
            c.alignment = al; c.font = fn

ws.freeze_panes = 'A2'
ws.auto_filter.ref = ws.dimensions

# Метаданни
ws_m = wb.create_sheet('Метаданни')
meta = [
    ('Генерирано на:', datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')),
    ('Входен файл:', INPUT_XLSX),
    ('Проверени фирми:', done),
    ('С поръчки (ДА):', hits),
    ('Без поръчки (НЕ):', misses),
    ('Грешки:', errors),
    ('Данни от:', 'sigma.midt.bg (CC-BY 4.0) 2020–2026'),
    ('Валута:', 'Евро (EUR)'),
]
for ri, (lab, val) in enumerate(meta, 1):
    ws_m.cell(ri,1).value=lab; ws_m.cell(ri,1).font=Font(bold=True,name='Calibri')
    ws_m.cell(ri,2).value=val; ws_m.cell(ri,2).font=Font(name='Calibri')
ws_m.column_dimensions['A'].width=35; ws_m.column_dimensions['B'].width=45

# Топ поръчки
ws_t = wb.create_sheet('Топ поръчки')
top = df[df['SIGMA участие']=='ДА'].copy().sort_values('SIGMA обща сума (€)', ascending=False)
top_h = ['Фирма','ЕИК','Статус','SIGMA обща сума (€)','SIGMA брой договори',
         'SIGMA основен сектор','SIGMA период','SIGMA линк']
for ci_t, h in enumerate(top_h, 1):
    c = ws_t.cell(1, ci_t)
    c.value=h; c.fill=fill_hdr; c.font=fh; c.alignment=ac

for ri, (_, row) in enumerate(top.iterrows(), 2):
    vals = [str(row.get('Фирма','')), str(row.get('ЕИК','')), str(row.get('Статус','')),
            row.get('SIGMA обща сума (€)'), row.get('SIGMA брой договори'),
            str(row.get('SIGMA основен сектор','')), str(row.get('SIGMA период','')),
            str(row.get('SIGMA линк',''))]
    for ci_t, val in enumerate(vals, 1):
        c = ws_t.cell(ri, ci_t)
        c.fill = fill_yes; c.border = thin
        if ci_t == 4:
            try:
                c.value = float(val); c.number_format='#,##0.00'
                c.alignment=ar; c.font=Font(bold=True,color='0070C0',name='Calibri',size=10)
            except (ValueError,TypeError):
                c.value=val; c.alignment=al; c.font=fn
        elif ci_t == 5:
            try: c.value=int(float(str(val))); c.alignment=ac
            except: c.value=val; c.alignment=ac
            c.font=fn
        else:
            c.value=val; c.alignment=al; c.font=fn

ws_t.column_dimensions['A'].width=45; ws_t.column_dimensions['B'].width=14
ws_t.column_dimensions['C'].width=20; ws_t.column_dimensions['D'].width=20
ws_t.column_dimensions['E'].width=18; ws_t.column_dimensions['F'].width=35
ws_t.column_dimensions['G'].width=22; ws_t.column_dimensions['H'].width=45
ws_t.freeze_panes='A2'

wb.save(OUTPUT_XLSX)
log(f'  ✔ Excel записан: {OUTPUT_XLSX}', GREEN)
log(f'  ✔ Лист „Топ поръчки": {len(top)} фирми', GREEN)

# Архивиране
os.makedirs(TEMP_FOLDER, exist_ok=True)
if os.path.exists(TEMP_OUTPUT):
    ts = datetime.datetime.now().strftime('%Y-%m-%d_%H-%M-%S')
    shutil.move(TEMP_OUTPUT, os.path.join(TEMP_FOLDER, f'temp_sigma_{ts}.jsonl'))

# ══════════════════════════════════════════════════════════════════════════════
# ФИНАЛЕН ОТЧЕТ
# ══════════════════════════════════════════════════════════════════════════════
log_section('100% ГОТОВО!')
log(f'  Проверени фирми  : {done:,}', BOLD)
log(f'  С поръчки        : {hits:,}', GREEN)
log(f'  Без поръчки      : {misses:,}', GREY)
log(f'  Грешки           : {errors:,}', RED if errors else GREY)
if hits > 0:
    total_sum = df.loc[df['SIGMA участие']=='ДА','SIGMA обща сума (€)'].sum(skipna=True)
    log(f'  Обща сума (€)    : {total_sum:,.0f}', CYAN+BOLD)
log(f'\n  Изходен файл     : {OUTPUT_XLSX}', BOLD)
log(f'  Лог файл         : {LOG_FILE}', GREY)
_log_fh.close()