# -*- coding: utf-8 -*-
"""
REPORT.PY – ОПГ АНАЛИЗ HTML РЕПОРТ
══════════════════════════════════════════════════════════════════════════════
Чете всички налични файлове от папката и генерира единичен HTML репорт:

  GEPHI_nodes.csv      – участници и техните профили
  GEPHI_edges.csv      – взаимовръзки между участниците
  opg.data.NAP.xlsx    – НАП задължения на фирмите (по желание)
  opg.data.SIGMA.xlsx  – обществени поръчки (по желание)

Изход: opg_report.html – единичен файл, отваря се в браузър.
       При Ctrl+P → Save as PDF се форматира перфектно за A4.
══════════════════════════════════════════════════════════════════════════════
"""

import os
import json
import datetime
import urllib.request
import pandas as pd

# ══════════════════════════════════════════════════════════════════════════════
# КОНФИГУРАЦИЯ
# ══════════════════════════════════════════════════════════════════════════════
BASE_DIR    = r'C:\python apps\opg filter'
NODES_FILE  = os.path.join(BASE_DIR, 'GEPHI_nodes.csv')
EDGES_FILE  = os.path.join(BASE_DIR, 'GEPHI_edges.csv')
NAP_FILE    = os.path.join(BASE_DIR, 'opg.data.NAP.xlsx')
SIGMA_FILE  = os.path.join(BASE_DIR, 'opg.data.SIGMA.xlsx')
OUTPUT_HTML = os.path.join(BASE_DIR, 'opg_report.html')
TOTALS_FILE = os.path.join(BASE_DIR, 'GEPHI_totals.json')

D3_URL      = 'https://cdnjs.cloudflare.com/ajax/libs/d3/7.9.0/d3.min.js'

# Неотменимо фиксиран курс BGN→EUR. Ползва се само ако GEPHI_nodes.csv е
# генериран от стара версия на OPG_visualizer.py без колоната NAP_Debt_EUR.
BGN_EUR_RATE = 1.95583
D3_CACHE    = os.path.join(BASE_DIR, 'd3.min.js')   # кешираме локално

# ══════════════════════════════════════════════════════════════════════════════
# LOGGING
# ══════════════════════════════════════════════════════════════════════════════
RESET="\033[0m"; BOLD="\033[1m"; GREEN="\033[92m"; YELLOW="\033[93m"
CYAN="\033[96m"; GREY="\033[90m"; RED="\033[91m"

def log(msg, color=RESET):
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    print(f'{GREY}[{ts}]{RESET} {color}{msg}{RESET}')

def log_section(t):
    s='═'*60; log(s,CYAN); log(f'  {t}',CYAN+BOLD); log(s,CYAN)

# ══════════════════════════════════════════════════════════════════════════════
# ЧЕТЕНЕ НА ДАННИТЕ
# ══════════════════════════════════════════════════════════════════════════════
log_section('REPORT.PY – ГЕНЕРИРАНЕ НА HTML РЕПОРТ')
log(f'Старт: {datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}', BOLD)

def safe_float(v):
    try:
        f = float(v)
        import math
        return 0.0 if math.isnan(f) else f
    except (TypeError, ValueError):
        return 0.0

def safe_int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0

def safe_str(v):
    s = str(v or '').strip()
    return '' if s in ('nan', 'None', '') else s

# ── Nodes ──────────────────────────────────────────────────────────────────
if not os.path.exists(NODES_FILE):
    log(f'✖ Не намерен: {NODES_FILE}', RED)
    raise SystemExit(1)

log(f'Зареждане на {NODES_FILE} ...', YELLOW)
df_nodes = pd.read_csv(NODES_FILE)
log(f'  ✔ {len(df_nodes)} участника', GREEN)

# ── Edges ──────────────────────────────────────────────────────────────────
if not os.path.exists(EDGES_FILE):
    log(f'✖ Не намерен: {EDGES_FILE}', RED)
    raise SystemExit(1)

log(f'Зареждане на {EDGES_FILE} ...', YELLOW)
# Празен файл без заглавен ред е законен случай: набор, в който никои
# двама не делят достатъчно фирми. По-старите версии на визуализатора
# записваха такъв файл без колони, затова го посрещаме тук вместо да
# спираме с неразбираема грешка от pandas.
EDGE_COLUMNS = [
    'Source', 'Source_ID', 'Target', 'Target_ID', 'Weight',
    'Общи_фирми', 'Финансови_фирми', 'Структурни_фирми',
    'НАП_дълг_общи_лв', 'НАП_дълг_общи_€', 'Поръчки_общи_€',
    'Еврофондове_общи_€', 'Грантове_общи_€', 'Тип_връзка', 'Фирми_ЕИК',
]
try:
    df_edges = pd.read_csv(EDGES_FILE)
except pd.errors.EmptyDataError:
    df_edges = pd.DataFrame(columns=EDGE_COLUMNS)
    log('  ⚠ Файлът е празен — няма нито една връзка', YELLOW)

if not len(df_edges):
    log('  ⚠ Нула взаимовръзки в този набор.', YELLOW + BOLD)
    log('    Докладът ще се направи, но графът ще е само от точки', GREY)
    log('    без линии, а панелът с връзките ще липсва.', GREY)
else:
    log(f'  ✔ {len(df_edges)} взаимовръзки', GREEN)

# ── Суми по уникални фирми (GEPHI_totals.json) ─────────────────────────────
# Сборът на профилите по участници брои една фирма толкова пъти, колкото
# участници от ядрото има в нея. За шапката ползваме сумите по уникален ЕИК.
totals = None
if os.path.exists(TOTALS_FILE):
    with open(TOTALS_FILE, 'r', encoding='utf-8') as _f:
        totals = json.load(_f)
    log(f'  ✔ GEPHI_totals.json — {totals["firms_unique"]} уникални фирми', GREEN)
else:
    log('  ⚠ GEPHI_totals.json липсва — шапката ще показва сбор по участници,', YELLOW)
    log('    което брои двойно фирмите с няколко участници. Пусни Визуализация.', YELLOW)

# ── NAP (по желание) ───────────────────────────────────────────────────────
has_nap = os.path.exists(NAP_FILE)
if has_nap:
    log(f'Зареждане на {NAP_FILE} ...', YELLOW)
    df_nap = pd.read_excel(NAP_FILE, dtype={'ЕИК': str})
    log(f'  ✔ {len(df_nap)} фирми (НАП)', GREEN)
else:
    log(f'  ℹ NAP файлът не е намерен – пропускам', GREY)
    df_nap = None

# ── SIGMA (по желание) ─────────────────────────────────────────────────────
has_sigma = os.path.exists(SIGMA_FILE)
if has_sigma:
    log(f'Зареждане на {SIGMA_FILE} ...', YELLOW)
    df_sigma = pd.read_excel(SIGMA_FILE, dtype={'ЕИК': str})
    log(f'  ✔ {len(df_sigma)} фирми (SIGMA)', GREEN)
else:
    log(f'  ℹ SIGMA файлът не е намерен – пропускам', GREY)
    df_sigma = None

# ══════════════════════════════════════════════════════════════════════════════
# ПОДГОТОВКА НА JSON ДАННИТЕ
# ══════════════════════════════════════════════════════════════════════════════
log_section('ПОДГОТОВКА НА ДАННИТЕ')

# Брой редове, за които се е наложило резервно превалутиране
legacy_lv_rows = 0

def nap_eur_of(r):
    """НАП дълг в евро. Предпочита официалната сума от НАП;
    пада на превалутиране само при стар CSV без колоната."""
    global legacy_lv_rows
    eur = safe_float(r.get('NAP_Debt_EUR', 0))
    if eur > 0:
        return eur
    lv = safe_float(r.get('NAP_Debt_LV', 0))
    if lv > 0:
        legacy_lv_rows += 1
        return round(lv / BGN_EUR_RATE, 2)
    return 0.0

def edge_nap_eur_of(r):
    """Същото, но за ръбовете."""
    global legacy_lv_rows
    eur = safe_float(r.get('НАП_дълг_общи_€', 0))
    if eur > 0:
        return eur
    lv = safe_float(r.get('НАП_дълг_общи_лв', 0))
    if lv > 0:
        legacy_lv_rows += 1
        return round(lv / BGN_EUR_RATE, 2)
    return 0.0

nodes_json = []
for _, r in df_nodes.iterrows():
    nodes_json.append({
        'id':             safe_str(r.get('Id')),
        'label':          safe_str(r.get('Label')),
        'group':          safe_str(r.get('Group')),
        'firms':          safe_int(r.get('Firms_Total', 0)),
        'firms_active':   safe_int(r.get('Firms_Active', 0)),
        'firms_inactive': safe_int(r.get('Firms_Inactive', 0)),
        'nap':            nap_eur_of(r),
        'nap_firms':      safe_int(r.get('NAP_Firms', 0)),
        'sigma':          safe_float(r.get('Sigma_EUR', 0)),
        'sigma_firms':    safe_int(r.get('Sigma_Firms', 0)),
        'eu':             safe_float(r.get('EU_EUR', 0)),
        'dfz':            safe_float(r.get('DFZ_EUR', 0)),
        'grant':          safe_float(r.get('Grant_EUR', 0)),
        'roles':          safe_str(r.get('Roles', '')),
        'weight':         safe_int(r.get('Weight', 0)),
    })

edges_json = []
for _, r in df_edges.iterrows():
    edges_json.append({
        'source':        safe_str(r.get('Source_ID')),
        'target':        safe_str(r.get('Target_ID')),
        'source_label':  safe_str(r.get('Source')),
        'target_label':  safe_str(r.get('Target')),
        'weight':        safe_int(r.get('Weight', 0)),
        'type':          safe_str(r.get('Тип_връзка', 'Структурна')),
        'nap':           edge_nap_eur_of(r),
        'sigma':         safe_float(r.get('Поръчки_общи_€', 0)),
        'eu':            safe_float(r.get('Еврофондове_общи_€', 0)),
        'grant':         safe_float(r.get('Грантове_общи_€', 0)),
        'fin_firms':     safe_int(r.get('Финансови_фирми', 0)),
        'str_firms':     safe_int(r.get('Структурни_фирми', 0)),
    })

# Обобщени статистики
total_nap      = sum(n['nap']    for n in nodes_json)
total_sigma    = sum(n['sigma']  for n in nodes_json)
total_eu       = sum(n['eu']     for n in nodes_json)
total_dfz      = sum(n['dfz']    for n in nodes_json)
total_grant    = sum(n['grant']  for n in nodes_json)
total_firms    = sum(n['firms']  for n in nodes_json)
total_inactive = sum(n['firms_inactive'] for n in nodes_json)
nap_persons    = sum(1 for n in nodes_json if n['nap'] > 0)
sig_persons    = sum(1 for n in nodes_json if n['sigma'] > 0)
eu_persons     = sum(1 for n in nodes_json if n['eu'] > 0)
dfz_persons    = sum(1 for n in nodes_json if n['dfz'] > 0)
grant_persons  = sum(1 for n in nodes_json if n['grant'] > 0)
fin_edges      = sum(1 for e in edges_json if e['type'] == 'Финансова')
mix_edges      = sum(1 for e in edges_json if e['type'] == 'Смесена')
str_edges      = sum(1 for e in edges_json if e['type'] == 'Структурна')

log(f'  Участници в ядрото  : {len(nodes_json)}', BOLD)
log(f'  Фирмени участия     : {total_firms} (заличени: {total_inactive})', CYAN)
if totals:
    log(f'  Уникални фирми      : {totals["firms_unique"]} '
        f'(заличени: {totals["firms_inactive"]})', CYAN)
log(f'  Взаимовръзки        : {len(edges_json)} (Фин={fin_edges} / Смес={mix_edges} / Стр={str_edges})', CYAN)
if legacy_lv_rows:
    log(f'  ⚠ {legacy_lv_rows} реда без еврова колона — превалутирани по '
        f'{BGN_EUR_RATE}. Пусни наново Визуализация за официалните суми.', YELLOW)

# Логът показва същите числа, които влизат в шапката на доклада —
# по уникална фирма. Сборът по участници се вижда отдолу, в сиво.
if totals:
    log(f'\n  ── По УНИКАЛНИ фирми (в шапката на доклада) ──', BOLD)
    log(f'  Общ НАП дълг        : {totals["nap_eur"]:,.0f} € '
        f'({totals["nap_firms"]} фирми / {nap_persons} лица)', RED)
    log(f'  Обществени поръчки  : {totals["sigma_eur"]:,.0f} € '
        f'({totals["sigma_firms"]} фирми / {sig_persons} лица)', YELLOW)
    log(f'  Европейско фин.     : {totals["eu_eur"]:,.0f} € '
        f'({totals["eu_firms"]} фирми / {eu_persons} лица)', GREEN)
    log(f'  ДФЗ                 : {totals["dfz_eur"]:,.0f} € '
        f'({totals["dfz_firms"]} фирми / {dfz_persons} лица)', GREEN)
    log(f'  Грантове            : {totals["grant_eur"]:,.0f} € '
        f'({totals["grant_firms"]} фирми / {grant_persons} лица)', GREEN)

    _f_nap = total_nap / totals['nap_eur'] if totals['nap_eur'] else 0
    log(f'\n  ── Сбор по участници (не се публикува) ──', GREY)
    log(f'  Общ НАП дълг        : {total_nap:,.0f} €'
        + (f'  ({_f_nap:.2f}x)' if _f_nap else ''), GREY)
    log(f'  Обществени поръчки  : {total_sigma:,.0f} €', GREY)
    log(f'  Европейско фин.     : {total_eu:,.0f} €', GREY)
    log(f'  ДФЗ                 : {total_dfz:,.0f} €', GREY)
    log(f'  Грантове            : {total_grant:,.0f} €', GREY)
else:
    log(f'  Общ НАП дълг        : {total_nap:,.0f} € ({nap_persons} лица)', RED)
    log(f'  Обществени поръчки  : {total_sigma:,.0f} € ({sig_persons} лица)', YELLOW)
    log(f'  Европейско фин.     : {total_eu:,.0f} € ({eu_persons} лица)', GREEN)
    log(f'  Грантове            : {total_grant:,.0f} € ({grant_persons} лица)', GREEN)

report_date = datetime.datetime.now().strftime('%d.%m.%Y %H:%M')

data_json = json.dumps(
    {'nodes': nodes_json, 'edges': edges_json, 'totals': totals},
    ensure_ascii=False
)

# ══════════════════════════════════════════════════════════════════════════════
# HTML ГЕНЕРИРАНЕ
# ══════════════════════════════════════════════════════════════════════════════
log_section('ЗАРЕЖДАНЕ НА D3.JS')

d3_source = ''
# 1. Проверяваме локален кеш (валиден D3 е >50KB)
if os.path.exists(D3_CACHE):
    with open(D3_CACHE, 'r', encoding='utf-8') as f:
        d3_source = f.read()
    if len(d3_source) > 50000:
        log(f'  ✔ D3.js зареден от кеш ({len(d3_source)//1024} KB)', GREEN)
    else:
        log(f'  ⚠ Кешираният файл е невалиден ({len(d3_source)} байта) — свалям наново', YELLOW)
        d3_source = ''

# 2. Сваляме от интернет ако няма валиден кеш
if not d3_source:
    try:
        log(f'  Сваляне на D3.js от {D3_URL} ...', YELLOW)
        req = urllib.request.Request(D3_URL, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=30) as resp:
            d3_source = resp.read().decode('utf-8')
        if len(d3_source) > 50000:
            with open(D3_CACHE, 'w', encoding='utf-8') as f:
                f.write(d3_source)
            log(f'  ✔ D3.js свален и кеширан ({len(d3_source)//1024} KB)', GREEN)
        else:
            raise ValueError(f'Файлът е твърде малък ({len(d3_source)} байта) — вероятно грешка от CDN')
    except Exception as e:
        log(f'  ⚠ Не можа да се свали D3.js: {e}', RED)
        log(f'  ⚠ Мрежата ще работи само с интернет връзка.', YELLOW)
        d3_source = ''

d3_tag = f'<script>{d3_source}</script>' if d3_source else \
         '<script src="https://cdnjs.cloudflare.com/ajax/libs/d3/7.9.0/d3.min.js"></script>'

# ══════════════════════════════════════════════════════════════════════════════
# HTML ГЕНЕРИРАНЕ
# ══════════════════════════════════════════════════════════════════════════════
log_section('ГЕНЕРИРАНЕ НА HTML')

html = f"""<!DOCTYPE html>
<html lang="bg">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1, maximum-scale=5">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="theme-color" content="#0d1117">
<title>ОПГ Анализ — Мрежов доклад</title>
{d3_tag}
<style>
@media print {{
  .no-print {{ display: none !important; }}
  .page-break {{ page-break-before: always; }}
  body {{ background: #fff !important; color: #000 !important; font-size: 10pt; }}
  .card {{ box-shadow: none !important; border: 1px solid #ccc !important; }}
  #network-svg {{ height: 480px !important; }}
  h1 {{ font-size: 18pt !important; }}
  h2 {{ font-size: 13pt !important; }}
  .stat-value {{ font-size: 20pt !important; }}
  table {{ font-size: 8pt !important; }}
  thead th {{ background: #eee !important; color: #000 !important; }}
  .badge {{ border: 1px solid #ccc !important; }}
  .nap-val, .sig-val, .firm-val {{ color: #000 !important; font-weight: bold; }}
}}
*, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
:root {{
  --bg:       #0d1117; --surface: #161b22; --surface2: #1f2937;
  --border:   #30363d; --text:    #e6edf3; --muted:    #8b949e;
  --accent:   #c9372c; --accent2: #1f6feb; --gold:     #d29922;
  --green:    #3fb950; --red:     #f85149; --orange:   #f0883e;
  --org: #f85149; --key: #f0883e; --act: #3fb950; --par: #8b949e;
  --e-fin: #f85149; --e-mix: #f0883e; --e-str: #1f6feb;
}}
html {{ -webkit-text-size-adjust: 100%; }}
body {{
  background: var(--bg); color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', system-ui, sans-serif;
  font-size: 14px; line-height: 1.6;
  -webkit-font-smoothing: antialiased;
}}
.container {{ max-width: 1200px; margin: 0 auto; padding: 0 16px; }}
@media (min-width: 600px) {{ .container {{ padding: 0 24px; }} }}

/* ── HEADER ── */
header {{
  background: linear-gradient(135deg,#0d1117 0%,#161b22 50%,#1a0a0a 100%);
  border-bottom: 2px solid var(--accent);
  padding: 24px 0 20px;
}}
@media (min-width: 600px) {{ header {{ padding: 32px 0 24px; }} }}
.header-inner {{ display: flex; align-items: flex-start; justify-content: space-between; gap: 16px; flex-wrap: wrap; }}
.header-badge {{ display: inline-block; background: var(--accent); color: #fff; font-size: 10px; font-weight: 700; letter-spacing: 2px; text-transform: uppercase; padding: 3px 10px; border-radius: 2px; margin-bottom: 10px; }}
h1 {{ font-size: 22px; font-weight: 700; color: #fff; letter-spacing: -0.5px; line-height: 1.2; }}
@media (min-width: 600px) {{ h1 {{ font-size: 28px; }} }}
h1 span {{ color: var(--accent); }}
.header-meta {{ color: var(--muted); font-size: 12px; margin-top: 6px; }}
.print-btn {{
  background: var(--surface2); border: 1px solid var(--border);
  color: var(--text); padding: 10px 18px; border-radius: 6px;
  cursor: pointer; font-size: 14px; font-weight: 500; white-space: nowrap;
  -webkit-tap-highlight-color: transparent;
  touch-action: manipulation;
}}
.print-btn:hover, .print-btn:active {{ background: var(--border); }}

/* ── STAT CARDS ── */
.stats-grid {{
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px; padding: 20px 0 16px;
}}
@media (min-width: 500px) {{ .stats-grid {{ grid-template-columns: repeat(3, 1fr); gap: 12px; }} }}
@media (min-width: 900px) {{ .stats-grid {{ grid-template-columns: repeat(8, 1fr); gap: 10px; padding: 28px 0 20px; }} }}
.stat-card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 14px 16px; }}
@media (min-width: 600px) {{ .stat-card {{ padding: 18px 20px; }} }}
.stat-label {{ font-size: 10px; color: var(--muted); text-transform: uppercase; letter-spacing: 1px; margin-bottom: 6px; }}
.stat-value {{ font-size: 22px; font-weight: 700; line-height: 1; }}
@media (min-width: 600px) {{ .stat-value {{ font-size: 28px; }} }}
.stat-value.red {{ color: var(--red); }} .stat-value.gold {{ color: var(--gold); }}
.stat-value.blue {{ color: var(--accent2); }} .stat-value.green {{ color: var(--green); }}
.stat-sub {{ font-size: 10px; color: var(--muted); margin-top: 4px; }}
.stats-note {{ font-size: 11px; color: var(--muted); line-height: 1.5;
  border-left: 2px solid var(--border); padding-left: 10px; margin-bottom: 4px; }}
.stats-note strong {{ color: var(--text); font-weight: 600; }}

/* ── SECTIONS ── */
.section {{ padding: 18px 0; }}
@media (min-width: 600px) {{ .section {{ padding: 24px 0; }} }}
h2 {{ font-size: 15px; font-weight: 600; color: #fff; border-bottom: 1px solid var(--border); padding-bottom: 10px; margin-bottom: 16px; display: flex; align-items: center; gap: 8px; }}
@media (min-width: 600px) {{ h2 {{ font-size: 17px; }} }}

/* ── NETWORK ── */
.network-wrap {{ background: var(--surface); border: 1px solid var(--border); border-radius: 8px; overflow: hidden; position: relative; touch-action: none; }}
#network-svg {{ width: 100%; height: 360px; display: block; }}
@media (min-width: 600px) {{ #network-svg {{ height: 480px; }} }}
@media (min-width: 900px) {{ #network-svg {{ height: 580px; }} }}
.network-legend {{
  position: absolute; top: 10px; right: 10px;
  background: rgba(13,17,23,.94); border: 1px solid var(--border);
  border-radius: 6px; padding: 10px 12px; font-size: 10px;
}}
@media (min-width: 600px) {{ .network-legend {{ font-size: 11px; padding: 12px 16px; }} }}
.legend-title {{ color: var(--muted); font-weight: 600; letter-spacing: 1px; text-transform: uppercase; font-size: 9px; margin-bottom: 7px; }}
.legend-row {{ display: flex; align-items: center; gap: 7px; margin-bottom: 4px; color: var(--text); }}
.legend-dot {{ width: 9px; height: 9px; border-radius: 50%; flex-shrink: 0; }}
.legend-line {{ width: 20px; height: 3px; flex-shrink: 0; border-radius: 2px; }}
.network-controls {{ position: absolute; bottom: 12px; left: 12px; display: flex; gap: 8px; }}
.ctrl-btn {{
  background: rgba(13,17,23,.88); border: 1px solid var(--border);
  color: var(--text); width: 36px; height: 36px; border-radius: 6px;
  cursor: pointer; font-size: 18px; display: flex; align-items: center; justify-content: center;
  -webkit-tap-highlight-color: transparent; touch-action: manipulation;
}}
@media (min-width: 600px) {{ .ctrl-btn {{ width: 30px; height: 30px; font-size: 16px; border-radius: 4px; }} }}
.ctrl-btn:active {{ background: var(--surface2); }}

/* ── TOOLTIP (desktop) / PANEL (mobile) ── */
#tooltip {{
  position: fixed; background: var(--surface); border: 1px solid var(--border);
  border-radius: 8px; padding: 12px 16px; font-size: 12px;
  pointer-events: none; z-index: 999; display: none;
  max-width: 260px; box-shadow: 0 8px 24px rgba(0,0,0,.5);
}}
#tooltip .tt-name {{ font-size: 13px; font-weight: 600; color: #fff; margin-bottom: 8px; padding-bottom: 8px; border-bottom: 1px solid var(--border); }}
#tooltip .tt-row {{ display: flex; justify-content: space-between; gap: 16px; margin-bottom: 3px; }}
#tooltip .tt-key {{ color: var(--muted); }} #tooltip .tt-val {{ font-weight: 600; }}
#tooltip .tt-val.red {{ color: var(--red); }} #tooltip .tt-val.gold {{ color: var(--gold); }}

/* Mobile tap panel (replaces tooltip on touch devices) */
#tap-panel {{
  display: none; position: absolute; bottom: 0; left: 0; right: 0;
  background: var(--surface); border-top: 1px solid var(--border);
  padding: 14px 16px; z-index: 10; font-size: 13px;
}}
#tap-panel .tt-name {{ font-weight: 700; color: #fff; margin-bottom: 8px; font-size: 14px; }}
#tap-panel .tt-row {{ display: flex; justify-content: space-between; gap: 12px; margin-bottom: 4px; }}
#tap-panel .tt-key {{ color: var(--muted); font-size: 12px; }}
#tap-panel .tt-val {{ font-weight: 600; }}
#tap-panel .tt-val.red {{ color: var(--red); }}
#tap-panel .tt-val.gold {{ color: var(--gold); }}
#tap-close {{ float: right; background: none; border: none; color: var(--muted); font-size: 20px; cursor: pointer; padding: 0 0 4px 12px; line-height: 1; }}

/* ── TABLES ── */
.table-wrap {{ overflow-x: auto; -webkit-overflow-scrolling: touch; }}
table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
@media (min-width: 600px) {{ table {{ font-size: 13px; }} }}
thead th {{ background: var(--surface2); color: var(--muted); font-size: 10px; font-weight: 600; letter-spacing: 1px; text-transform: uppercase; padding: 9px 10px; text-align: left; border-bottom: 1px solid var(--border); white-space: nowrap; }}
@media (min-width: 600px) {{ thead th {{ padding: 10px 14px; }} }}
tbody tr {{ border-bottom: 1px solid var(--border); }}
tbody tr:active {{ background: var(--surface2); }}
@media (hover:hover) {{ tbody tr:hover {{ background: var(--surface2); }} }}
tbody td {{ padding: 9px 10px; vertical-align: middle; }}
@media (min-width: 600px) {{ tbody td {{ padding: 10px 14px; }} }}
.badge {{ display: inline-block; padding: 2px 7px; border-radius: 3px; font-size: 10px; font-weight: 700; letter-spacing: 0.5px; }}
.badge-org {{ background: rgba(248,81,73,.18); color: var(--red); }}
.badge-key {{ background: rgba(240,136,62,.18); color: var(--orange); }}
.badge-act {{ background: rgba(63,185,80,.18); color: var(--green); }}
.badge-par {{ background: rgba(139,148,158,.15); color: var(--muted); }}
.badge-fin {{ background: rgba(248,81,73,.15); color: var(--red); }}
.badge-mix {{ background: rgba(240,136,62,.15); color: var(--orange); }}
.badge-str {{ background: rgba(31,111,235,.15); color: var(--accent2); }}
.name-cell {{ font-weight: 600; color: #fff; }}
.nap-val {{ color: var(--red); font-weight: 600; }}
.sig-val {{ color: var(--gold); font-weight: 600; }}
.firm-val {{ color: var(--accent2); font-weight: 600; }}

/* ── TWO COL ── */
.two-col {{ display: grid; grid-template-columns: 1fr; gap: 16px; }}
@media (min-width: 700px) {{ .two-col {{ grid-template-columns: 1fr 1fr; gap: 20px; }} }}
.card {{ background: var(--surface); border: 1px solid var(--border); border-radius: 8px; padding: 16px; }}
@media (min-width: 600px) {{ .card {{ padding: 20px; }} }}
.card h3 {{ font-size: 12px; color: var(--muted); font-weight: 600; letter-spacing: 1px; text-transform: uppercase; margin-bottom: 12px; }}

/* ── FULL LIST ── */
footer {{ border-top: 1px solid var(--border); padding: 16px 0; color: var(--muted); font-size: 11px; display: flex; justify-content: space-between; flex-wrap: wrap; gap: 8px; }}
.sort-btn {{ cursor: pointer; user-select: none; -webkit-tap-highlight-color: transparent; }}
.sort-btn:hover {{ color: #fff; }}
.sort-btn.asc::after  {{ content: ' ↑'; color: var(--accent2); }}
.sort-btn.desc::after {{ content: ' ↓'; color: var(--accent2); }}
#tbl-all tbody tr:nth-child(even) {{ background: rgba(255,255,255,0.02); }}
.row-num {{ color: var(--muted); font-size: 11px; text-align: right; }}
.roles-cell {{ font-size: 10px; color: var(--muted); max-width: 160px; }}
@media print {{
  #tbl-all {{ font-size: 7pt !important; }}
  #tbl-all td, #tbl-all th {{ padding: 3px 5px !important; }}
  .roles-cell {{ max-width: 100px !important; }}
}}
</style>
</style>
</head>
<body>

<div id="tooltip">
  <div class="tt-name" id="tt-name"></div>
  <div id="tt-body"></div>
</div>

<header>
  <div class="container">
    <div class="header-inner">
      <div>
        <div class="header-badge">Разузнавателен доклад</div>
        <h1>Мрежов анализ на<br><span>финансови взаимовръзки</span></h1>
        <div class="header-meta">Дата на генериране: {report_date}</div>
      </div>
      <button class="print-btn no-print" onclick="window.print()">⎙ Принтирай като PDF</button>
    </div>
  </div>
</header>

<div class="container">

  <div class="stats-grid">
    <div class="stat-card">
      <div class="stat-label">Участници в ядрото</div>
      <div class="stat-value blue" id="s-nodes">—</div>
      <div class="stat-sub">с ≥ 3 фирмени участия</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Фирми в мрежата</div>
      <div class="stat-value blue" id="s-firms">—</div>
      <div class="stat-sub" id="s-inactive-sub">—</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Общ НАП дълг</div>
      <div class="stat-value red" id="s-nap">—</div>
      <div class="stat-sub" id="s-nap-sub">—</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Обществени поръчки</div>
      <div class="stat-value gold" id="s-sigma">—</div>
      <div class="stat-sub" id="s-sigma-sub">—</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Европейско финансиране</div>
      <div class="stat-value green" id="s-eu">—</div>
      <div class="stat-sub" id="s-eu-sub">само Еврофондове</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Държавен фонд Земеделие</div>
      <div class="stat-value green" id="s-dfz">—</div>
      <div class="stat-sub" id="s-dfz-sub">—</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Грантове</div>
      <div class="stat-value green" id="s-grant">—</div>
      <div class="stat-sub" id="s-grant-sub">без Еврофондове</div>
    </div>
    <div class="stat-card">
      <div class="stat-label">Взаимовръзки</div>
      <div class="stat-value green" id="s-edges">—</div>
      <div class="stat-sub" id="s-edges-sub">—</div>
    </div>
  </div>

  <div class="stats-note" id="stats-note"></div>

  <div class="section">
    <h2>🕸 Мрежа на взаимовръзките</h2>
    <div class="network-wrap">
      <svg id="network-svg"></svg>
      <div class="network-legend no-print">
        <div class="legend-title">Групи</div>
        <div class="legend-row"><span class="legend-dot" style="background:var(--org)"></span>Организатор (≥20)</div>
        <div class="legend-row"><span class="legend-dot" style="background:var(--key)"></span>Ключов (≥10)</div>
        <div class="legend-row"><span class="legend-dot" style="background:var(--act)"></span>Активен (≥5)</div>
        <div class="legend-row"><span class="legend-dot" style="background:var(--par)"></span>Участник (≥3)</div>
        <div style="height:8px"></div>
        <div class="legend-title">Тип връзка</div>
        <div class="legend-row"><span class="legend-line" style="background:var(--e-fin)"></span>Финансова</div>
        <div class="legend-row"><span class="legend-line" style="background:var(--e-mix)"></span>Смесена</div>
        <div class="legend-row"><span class="legend-line" style="background:var(--e-str)"></span>Структурна</div>
      </div>
      <div class="network-controls no-print">
        <button class="ctrl-btn" id="btn-zoom-in">+</button>
        <button class="ctrl-btn" id="btn-zoom-out">−</button>
        <button class="ctrl-btn" id="btn-reset">⊙</button>
      </div>
      <!-- Мобилен панел при tap на възел -->
      <div id="tap-panel">
        <button id="tap-close">×</button>
        <div class="tt-name" id="tap-name"></div>
        <div id="tap-body"></div>
      </div>
    </div>
  </div>

  <div class="section page-break">
    <h2>👥 Топ участници</h2>
    <div class="two-col">
      <div class="card">
        <h3>🔴 По НАП дълг</h3>
        <div class="table-wrap"><table id="tbl-nap"></table></div>
      </div>
      <div class="card">
        <h3>💛 По обществени поръчки</h3>
        <div class="table-wrap"><table id="tbl-sigma"></table></div>
      </div>
    </div>
    <div class="two-col" style="margin-top:16px">
      <div class="card">
        <h3>🇪🇺 По европейско финансиране</h3>
        <div class="table-wrap"><table id="tbl-eu"></table></div>
      </div>
      <div class="card">
        <h3>🌾 По Държавен фонд Земеделие</h3>
        <div class="table-wrap"><table id="tbl-dfz"></table></div>
      </div>
    </div>
    <div class="two-col" style="margin-top:16px">
      <div class="card">
        <h3>🤝 По грантове </h3>
        <div class="table-wrap"><table id="tbl-grant"></table></div>
      </div>
    </div>
  </div>

  <div class="section">
    <h2>🏢 Топ 15 по брой фирмени участия</h2>
    <div class="table-wrap"><table id="tbl-firms"></table></div>
  </div>

  <div class="section page-break">
    <h2>🔗 Най-силни взаимовръзки</h2>
    <div class="table-wrap"><table id="tbl-edges"></table></div>
  </div>

  <div class="section page-break">
    <h2>📋 Пълен списък на участниците</h2>
    <p style="color:var(--muted);font-size:12px;margin-bottom:14px;">
      Всички {len(nodes_json)} участника в ядрото, сортирани по брой фирмени участия.
      Включва само лица с ≥ 3 участия.
    </p>
    <div class="table-wrap">
      <table id="tbl-all">
        <thead><tr>
          <th>#</th>
          <th>Участник</th>
          <th>Група</th>
          <th>Person ID</th>
          <th>ЕГН</th>
          <th>Общо фирми</th>
          <th>Активни</th>
          <th>Заличени</th>
          <th>% Заличени</th>
          <th>НАП дълг (€)</th>
          <th>НАП фирми</th>
          <th>Поръчки (€)</th>
          <th>Поръчки фирми</th>
          <th>Еврофондове (€)</th>
          <th>ДФЗ (€)</th>
          <th>Грантове (€)</th>
          <th>Роли</th>
        </tr></thead>
        <tbody id="tbody-all"></tbody>
      </table>
    </div>
  </div>

</div>

<div class="container">
  <footer>
    <div>ОПГ Анализ Система · Данни: gestapo.bg · НАП · sigma.midt.bg</div>
    <div>{report_date}</div>
  </footer>
</div>

<!-- Данните са в отделен JSON таг — iOS Safari го чете правилно -->
<script type="application/json" id="opg-data">{data_json}</script>

<script>
// iOS Safari изисква JSON.parse вместо директно вграден JS обект
const DATA = JSON.parse(document.getElementById('opg-data').textContent);

// Адаптивно скъсяване: при малки суми „0 млн.€" подвежда, затова
// слизаме до хиляди, а при много големи вдигаме до милиарди.
const fmt_big = v => {{
  const nf = d => new Intl.NumberFormat('bg-BG',{{maximumFractionDigits:d}});
  if (v >= 1e9) return nf(1).format(v/1e9) + ' млрд.€';
  if (v >= 1e7) return nf(0).format(v/1e6) + ' млн.€';
  if (v >= 1e6) return nf(1).format(v/1e6) + ' млн.€';
  if (v >= 1e3) return nf(0).format(v/1e3) + ' хил.€';
  if (v > 0)    return nf(0).format(v) + ' €';
  return '0 €';
}};
const fmt_eur = v => v > 0 ? new Intl.NumberFormat('bg-BG',{{maximumFractionDigits:0}}).format(v) + ' €' : '—';
const fmt_n   = v => new Intl.NumberFormat('bg-BG').format(v);

const GROUP_COLOR = {{ 'Организатор':'#f85149','Ключов':'#f0883e','Активен':'#3fb950','Участник':'#8b949e' }};
const EDGE_COLOR  = {{ 'Финансова':'#f85149','Смесена':'#f0883e','Структурна':'#1f6feb' }};
const GROUP_BADGE = {{ 'Организатор':'badge-org','Ключов':'badge-key','Активен':'badge-act','Участник':'badge-par' }};
const TYPE_BADGE  = {{ 'Финансова':'badge-fin','Смесена':'badge-mix','Структурна':'badge-str' }};

function badge(t,c) {{ return `<span class="badge ${{c}}">${{t}}</span>`; }}
function buildTable(el,headers,rows) {{
  el.innerHTML = `<thead><tr>${{headers.map(h=>`<th>${{h}}</th>`).join('')}}</tr></thead>`
    + `<tbody>${{rows.map(r=>`<tr>${{r.map(c=>`<td>${{c}}</td>`).join('')}}</tr>`).join('')}}</tbody>`;
}}

const nodes = DATA.nodes, edges = DATA.edges;
// T съдържа сумите по УНИКАЛНИ фирми. Ако липсва (стар GEPHI експорт),
// падаме на сбора по участници и го казваме открито под статистиките.
const T = DATA.totals || null;
const totalNAP      = nodes.reduce((s,n)=>s+n.nap,0);
const totalSigma    = nodes.reduce((s,n)=>s+n.sigma,0);
const totalEU       = nodes.reduce((s,n)=>s+(n.eu||0),0);
const totalDFZ      = nodes.reduce((s,n)=>s+(n.dfz||0),0);
const totalGrant    = nodes.reduce((s,n)=>s+(n.grant||0),0);
const totalFirms    = nodes.reduce((s,n)=>s+n.firms,0);
const totalInactive = nodes.reduce((s,n)=>s+n.firms_inactive,0);
const napPersons    = nodes.filter(n=>n.nap>0).length;
const sigPersons    = nodes.filter(n=>n.sigma>0).length;
const euPersons     = nodes.filter(n=>n.eu>0).length;
const dfzPersons    = nodes.filter(n=>n.dfz>0).length;
const grantPersons  = nodes.filter(n=>n.grant>0).length;
const finEdges      = edges.filter(e=>e.type==='Финансова').length;
const mixEdges      = edges.filter(e=>e.type==='Смесена').length;
const strEdges      = edges.filter(e=>e.type==='Структурна').length;

// Стойностите за шапката: по уникални фирми, ако са налични.
const S = {{
  nap:   T ? T.nap_eur   : totalNAP,
  sigma: T ? T.sigma_eur : totalSigma,
  eu:    T ? T.eu_eur    : totalEU,
  dfz:   T ? T.dfz_eur   : totalDFZ,
  grant: T ? T.grant_eur : totalGrant,
}};
// Склоняване: „1 фирми" е грозно, затова единственото число е отделно.
const pl = (n, one, many) => `${{fmt_n(n)}} ${{n === 1 ? one : many}}`;
const firmSub = (nPersons, nFirms) => T
  ? `${{pl(nPersons,'лице','лица')}} · ${{pl(nFirms,'фирма','фирми')}}`
  : pl(nPersons,'лице','лица');

document.getElementById('s-nodes').textContent = fmt_n(nodes.length);
document.getElementById('s-firms').textContent =
  fmt_n(T ? T.firms_unique : totalFirms);
document.getElementById('s-inactive-sub').textContent = T
  ? `${{pl(T.participations,'участие','участия')}} · `
    + `${{pl(T.firms_inactive,'заличена','заличени')}}`
  : `от тях заличени: ${{totalInactive}}`;
document.getElementById('s-nap').textContent = fmt_big(S.nap);
document.getElementById('s-nap-sub').textContent = firmSub(napPersons, T ? T.nap_firms : 0);
document.getElementById('s-sigma').textContent = fmt_big(S.sigma);
document.getElementById('s-sigma-sub').textContent = firmSub(sigPersons, T ? T.sigma_firms : 0);
document.getElementById('s-eu').textContent = fmt_big(S.eu);
document.getElementById('s-eu-sub').textContent = firmSub(euPersons, T ? T.eu_firms : 0);
document.getElementById('s-dfz').textContent = fmt_big(S.dfz);
document.getElementById('s-dfz-sub').textContent = firmSub(dfzPersons, T ? T.dfz_firms : 0);
document.getElementById('s-grant').textContent = fmt_big(S.grant);
document.getElementById('s-grant-sub').textContent = firmSub(grantPersons, T ? T.grant_firms : 0);
document.getElementById('s-edges').textContent = fmt_n(edges.length);
document.getElementById('s-edges-sub').textContent = `Фин: ${{finEdges}} · Смес: ${{mixEdges}} · Стр: ${{strEdges}}`;

document.getElementById('stats-note').innerHTML = T
  ? `Сумите в горните полета са изчислени по <strong>уникална фирма</strong> — `
    + `всяко дружество се брои по веднъж, независимо от броя участници в него. `
    + `Сумите в таблиците по-долу са на ниво участник и отразяват общия обем `
    + `на дружествата, в които лицето участва; те не се събират.`
  : `<strong>Внимание:</strong> сумите са сбор по участници. Дружество с `
    + `няколко участници се брои повече от веднъж, което ги завишава.`;

const topNAP = [...nodes].filter(n=>n.nap>0).sort((a,b)=>b.nap-a.nap).slice(0,8);
buildTable(document.getElementById('tbl-nap'),
  ['Участник','Група','Дълг (€)','Фирми'],
  topNAP.map(n=>[
    `<span class="name-cell">${{n.label}}</span>`,
    badge(n.group, GROUP_BADGE[n.group]||'badge-par'),
    `<span class="nap-val">${{fmt_eur(n.nap)}}</span>`,
    `<span class="firm-val">${{n.nap_firms}}</span>`,
  ]));

const topSIG = [...nodes].filter(n=>n.sigma>0).sort((a,b)=>b.sigma-a.sigma).slice(0,8);
buildTable(document.getElementById('tbl-sigma'),
  ['Участник','Група','Поръчки (€)','Фирми'],
  topSIG.map(n=>[
    `<span class="name-cell">${{n.label}}</span>`,
    badge(n.group, GROUP_BADGE[n.group]||'badge-par'),
    `<span class="sig-val">${{fmt_eur(n.sigma)}}</span>`,
    `<span class="firm-val">${{n.sigma_firms}}</span>`,
  ]));

const topEU = [...nodes].filter(n=>n.eu>0).sort((a,b)=>b.eu-a.eu).slice(0,8);
buildTable(document.getElementById('tbl-eu'),
  ['Участник','Група','Еврофондове (€)'],
  topEU.map(n=>[
    `<span class="name-cell">${{n.label}}</span>`,
    badge(n.group, GROUP_BADGE[n.group]||'badge-par'),
    `<span class="sig-val">${{fmt_eur(n.eu)}}</span>`,
  ]));

const topDFZ = [...nodes].filter(n=>n.dfz>0).sort((a,b)=>b.dfz-a.dfz).slice(0,8);
buildTable(document.getElementById('tbl-dfz'),
  ['Участник','Група','ДФЗ (€)'],
  topDFZ.map(n=>[
    `<span class="name-cell">${{n.label}}</span>`,
    badge(n.group, GROUP_BADGE[n.group]||'badge-par'),
    `<span class="sig-val">${{fmt_eur(n.dfz)}}</span>`,
  ]));

const topGrant = [...nodes].filter(n=>n.grant>0).sort((a,b)=>b.grant-a.grant).slice(0,8);
buildTable(document.getElementById('tbl-grant'),
  ['Участник','Група','Грантове (€)'],
  topGrant.map(n=>[
    `<span class="name-cell">${{n.label}}</span>`,
    badge(n.group, GROUP_BADGE[n.group]||'badge-par'),
    `<span class="sig-val">${{fmt_eur(n.grant)}}</span>`,
  ]));

const topFirms = [...nodes].sort((a,b)=>b.firms-a.firms).slice(0,15);
buildTable(document.getElementById('tbl-firms'),
  ['Участник','Група','Общо','Активни','Заличени','НАП дълг','Поръчки','Еврофондове','Грантове'],
  topFirms.map(n=>[
    `<span class="name-cell">${{n.label}}</span>`,
    badge(n.group, GROUP_BADGE[n.group]||'badge-par'),
    `<span class="firm-val">${{n.firms}}</span>`,
    `<span style="color:#3fb950">${{n.firms_active}}</span>`,
    n.firms_inactive>0 ? `<span style="color:#f85149">${{n.firms_inactive}}</span>` : `<span style="color:var(--muted)">0</span>`,
    n.nap>0 ? `<span class="nap-val">${{fmt_eur(n.nap)}}</span>` : `<span style="color:var(--muted)">—</span>`,
    n.sigma>0 ? `<span class="sig-val">${{fmt_eur(n.sigma)}}</span>` : `<span style="color:var(--muted)">—</span>`,
    n.eu>0 ? `<span class="sig-val">${{fmt_eur(n.eu)}}</span>` : `<span style="color:var(--muted)">—</span>`,
    n.grant>0 ? `<span class="sig-val">${{fmt_eur(n.grant)}}</span>` : `<span style="color:var(--muted)">—</span>`,
  ]));

const topEdges = [...edges].sort((a,b)=>b.weight-a.weight).slice(0,20);
buildTable(document.getElementById('tbl-edges'),
  ['Участник А','Участник Б','Общи фирми','Тип','НАП дълг','Поръчки','Еврофондове','Грантове'],
  topEdges.map(e=>[
    `<span class="name-cell">${{e.source_label}}</span>`,
    `<span class="name-cell">${{e.target_label}}</span>`,
    `<span class="firm-val">${{e.weight}}</span>`,
    badge(e.type, TYPE_BADGE[e.type]||''),
    e.nap>0 ? `<span class="nap-val">${{fmt_eur(e.nap)}}</span>` : `<span style="color:var(--muted)">—</span>`,
    e.sigma>0 ? `<span class="sig-val">${{fmt_eur(e.sigma)}}</span>` : `<span style="color:var(--muted)">—</span>`,
    e.eu>0 ? `<span class="sig-val">${{fmt_eur(e.eu)}}</span>` : `<span style="color:var(--muted)">—</span>`,
    e.grant>0 ? `<span class="sig-val">${{fmt_eur(e.grant)}}</span>` : `<span style="color:var(--muted)">—</span>`,
  ]));

// ── D3 NETWORK ─────────────────────────────────────────────────────────────
const svg = d3.select('#network-svg');
const svgEl = document.getElementById('network-svg');
const W = svgEl.clientWidth || 600;
const H = svgEl.clientHeight || 400;
const g = svg.append('g');

// Засичаме touch устройство
const isTouch = ('ontouchstart' in window) || navigator.maxTouchPoints > 0;

const zoom = d3.zoom().scaleExtent([0.1,6]).on('zoom', e => g.attr('transform', e.transform));
svg.call(zoom);
document.getElementById('btn-zoom-in').onclick  = () => svg.transition().call(zoom.scaleBy,1.4);
document.getElementById('btn-zoom-out').onclick = () => svg.transition().call(zoom.scaleBy,0.7);
document.getElementById('btn-reset').onclick    = () => svg.transition().call(zoom.transform,d3.zoomIdentity);

const connectedIds = new Set();
edges.forEach(e => {{ connectedIds.add(e.source); connectedIds.add(e.target); }});
let visNodes  = nodes.filter(n => connectedIds.has(n.id) || n.firms >= 5);
// При малък набор филтърът свежда графа до няколко самотни точки —
// тогава показваме цялото ядро, иначе картината е безсмислена.
if (visNodes.length < 8) visNodes = nodes.slice();
const visNodeIds = new Set(visNodes.map(n=>n.id));
const visEdges  = edges.filter(e => visNodeIds.has(e.source) && visNodeIds.has(e.target));

const maxFirms = Math.max(...visNodes.map(n=>n.firms));
const rScale = d3.scaleSqrt().domain([3,maxFirms]).range([isTouch ? 8 : 5, isTouch ? 32 : 28]);

const sim = d3.forceSimulation(visNodes)
  .force('link', d3.forceLink(visEdges).id(d=>d.id)
    .distance(d => 80 + (10-Math.min(d.weight,10))*8).strength(d=>0.3+d.weight*0.05))
  .force('charge', d3.forceManyBody().strength(-220))
  .force('center',  d3.forceCenter(W/2,H/2))
  .force('collide', d3.forceCollide().radius(d=>rScale(d.firms)+4));

const link = g.append('g').selectAll('line').data(visEdges).join('line')
  .attr('stroke', d => EDGE_COLOR[d.type]||'#444')
  .attr('stroke-width', d => Math.max(1.5, Math.min(d.weight*0.6, 6)))
  .attr('stroke-opacity', 0.55);

const node = g.append('g').selectAll('g').data(visNodes).join('g')
  .style('cursor','pointer')
  .call(d3.drag()
    .on('start',(e,d)=>{{ if(!e.active) sim.alphaTarget(0.3).restart(); d.fx=d.x; d.fy=d.y; }})
    .on('drag', (e,d)=>{{ d.fx=e.x; d.fy=e.y; }})
    .on('end',  (e,d)=>{{ if(!e.active) sim.alphaTarget(0); d.fx=null; d.fy=null; }}));

node.append('circle')
  .attr('r', d=>rScale(d.firms))
  .attr('fill', d=>GROUP_COLOR[d.group]||'#8b949e')
  .attr('fill-opacity',0.88)
  .attr('stroke', d=>GROUP_COLOR[d.group]||'#8b949e')
  .attr('stroke-width',1.5).attr('stroke-opacity',0.4);

// Etикети: на desktop ≥8 фирми, на touch ≥12 фирми (по-малко шум)
const labelThreshold = isTouch ? 12 : 8;
node.filter(d=>d.firms>=labelThreshold).append('text')
  .text(d=>d.label.split(' ').slice(0,3).join(' '))
  .attr('text-anchor','middle')
  .attr('dy', d=>rScale(d.firms)+12)
  .attr('font-size', d=>d.firms>=15 ? (isTouch?'11px':'10px') : (isTouch?'9px':'8.5px'))
  .attr('fill','#c9d1d9')
  .attr('pointer-events','none');

// ── Tooltip (desktop) / Tap panel (mobile) ──────────────────────────────
const tt = document.getElementById('tooltip');
const tapPanel = document.getElementById('tap-panel');
const tapClose = document.getElementById('tap-close');
tapClose.addEventListener('click', () => {{ tapPanel.style.display='none'; }});

function infoHTML(d) {{
  return `
    <div class="tt-row"><span class="tt-key">Група</span><span class="tt-val">${{d.group}}</span></div>
    <div class="tt-row"><span class="tt-key">Фирми</span><span class="tt-val">${{d.firms}}</span></div>
    <div class="tt-row"><span class="tt-key">Активни</span><span class="tt-val" style="color:#3fb950">${{d.firms_active}}</span></div>
    <div class="tt-row"><span class="tt-key">Заличени</span><span class="tt-val" style="color:#f85149">${{d.firms_inactive}}</span></div>
    ${{d.nap>0?`<div class="tt-row"><span class="tt-key">НАП дълг</span><span class="tt-val red">${{fmt_eur(d.nap)}}</span></div>`:''}}
    ${{d.sigma>0?`<div class="tt-row"><span class="tt-key">Поръчки</span><span class="tt-val gold">${{fmt_eur(d.sigma)}}</span></div>`:''}}
    ${{d.eu>0?`<div class="tt-row"><span class="tt-key">Еврофондове</span><span class="tt-val" style="color:var(--green)">${{fmt_eur(d.eu)}}</span></div>`:''}}
    ${{d.dfz>0?`<div class="tt-row"><span class="tt-key">ДФЗ</span><span class="tt-val" style="color:var(--green)">${{fmt_eur(d.dfz)}}</span></div>`:''}}
    ${{d.grant>0?`<div class="tt-row"><span class="tt-key">Грантове</span><span class="tt-val" style="color:var(--green)">${{fmt_eur(d.grant)}}</span></div>`:''}}
  `;
}}

function edgeInfoHTML(d) {{
  const sl = d.source_label || (d.source && d.source.label) || '';
  const tl = d.target_label || (d.target && d.target.label) || '';
  return {{
    title: sl + ' ↔ ' + tl,
    body: `
      <div class="tt-row"><span class="tt-key">Общи фирми</span><span class="tt-val">${{d.weight}}</span></div>
      <div class="tt-row"><span class="tt-key">Тип</span><span class="tt-val">${{d.type}}</span></div>
      ${{d.nap>0?`<div class="tt-row"><span class="tt-key">НАП дълг</span><span class="tt-val red">${{fmt_eur(d.nap)}}</span></div>`:''}}
      ${{d.sigma>0?`<div class="tt-row"><span class="tt-key">Поръчки</span><span class="tt-val gold">${{fmt_eur(d.sigma)}}</span></div>`:''}}
    `
  }};
}}

if (!isTouch) {{
  // Desktop: hover tooltip
  node.on('mousemove',(e,d)=>{{
    document.getElementById('tt-name').textContent = d.label;
    document.getElementById('tt-body').innerHTML = infoHTML(d);
    tt.style.display='block';
    tt.style.left=(e.clientX+14)+'px'; tt.style.top=(e.clientY-10)+'px';
  }}).on('mouseleave',()=>tt.style.display='none');

  link.on('mousemove',(e,d)=>{{
    const info = edgeInfoHTML(d);
    document.getElementById('tt-name').textContent = info.title;
    document.getElementById('tt-body').innerHTML = info.body;
    tt.style.display='block';
    tt.style.left=(e.clientX+14)+'px'; tt.style.top=(e.clientY-10)+'px';
  }}).on('mouseleave',()=>tt.style.display='none');
}} else {{
  // Mobile/tablet: tap показва долния панел
  node.on('click',(e,d)=>{{
    e.stopPropagation();
    document.getElementById('tap-name').textContent = d.label;
    document.getElementById('tap-body').innerHTML = infoHTML(d);
    tapPanel.style.display='block';
  }});
  link.on('click',(e,d)=>{{
    e.stopPropagation();
    const info = edgeInfoHTML(d);
    document.getElementById('tap-name').textContent = info.title;
    document.getElementById('tap-body').innerHTML = info.body;
    tapPanel.style.display='block';
  }});
  // Tap извън възел затваря панела
  svg.on('click', () => tapPanel.style.display='none');
}}

sim.on('tick',()=>{{
  link.attr('x1',d=>d.source.x).attr('y1',d=>d.source.y)
      .attr('x2',d=>d.target.x).attr('y2',d=>d.target.y);
  node.attr('transform',d=>`translate(${{d.x}},${{d.y}})`);
}});

// ── ПЪЛЕН СПИСЪК ───────────────────────────────────────────────────────────
// Сортиране по клик на заглавие
let allSortKey = 'firms', allSortDir = -1;

function renderAllTable() {{
  const sorted = [...nodes].sort((a,b) => {{
    let va = a[allSortKey], vb = b[allSortKey];
    if (typeof va === 'string') va = va.toLowerCase();
    if (typeof vb === 'string') vb = vb.toLowerCase();
    return allSortDir * (va > vb ? 1 : va < vb ? -1 : 0);
  }});

  const tbody = document.getElementById('tbody-all');
  tbody.innerHTML = sorted.map((n,i) => {{
    const pct = n.firms > 0 ? Math.round(n.firms_inactive/n.firms*100) : 0;
    const pct_color = pct >= 40 ? '#f85149' : pct >= 20 ? '#f0883e' : 'var(--muted)';
    return `<tr>
      <td class="row-num">${{i+1}}</td>
      <td class="name-cell">${{n.label}}</td>
      <td>${{badge(n.group, GROUP_BADGE[n.group]||'badge-par')}}</td>
      <td style="color:var(--muted);font-size:11px">${{n.id.startsWith('pid_') ? n.id.replace('pid_','') : '—'}}</td>
      <td style="color:var(--muted);font-size:11px">${{n.id.startsWith('egn_') ? n.id.replace('egn_','') : '—'}}</td>
      <td><span class="firm-val">${{n.firms}}</span></td>
      <td><span style="color:#3fb950">${{n.firms_active}}</span></td>
      <td>${{n.firms_inactive > 0 ? `<span style="color:#f85149">${{n.firms_inactive}}</span>` : `<span style="color:var(--muted)">0</span>`}}</td>
      <td><span style="color:${{pct_color}}">${{pct}}%</span></td>
      <td>${{n.nap > 0 ? `<span class="nap-val">${{fmt_eur(n.nap)}}</span>` : `<span style="color:var(--muted)">—</span>`}}</td>
      <td>${{n.nap_firms > 0 ? `<span style="color:var(--red)">${{n.nap_firms}}</span>` : `<span style="color:var(--muted)">—</span>`}}</td>
      <td>${{n.sigma > 0 ? `<span class="sig-val">${{fmt_eur(n.sigma)}}</span>` : `<span style="color:var(--muted)">—</span>`}}</td>
      <td>${{n.sigma_firms > 0 ? `<span style="color:var(--gold)">${{n.sigma_firms}}</span>` : `<span style="color:var(--muted)">—</span>`}}</td>
      <td>${{n.eu > 0 ? `<span class="sig-val">${{fmt_eur(n.eu)}}</span>` : `<span style="color:var(--muted)">—</span>`}}</td>
      <td>${{n.dfz > 0 ? `<span class="sig-val">${{fmt_eur(n.dfz)}}</span>` : `<span style="color:var(--muted)">—</span>`}}</td>
      <td>${{n.grant > 0 ? `<span class="sig-val">${{fmt_eur(n.grant)}}</span>` : `<span style="color:var(--muted)">—</span>`}}</td>
      <td class="roles-cell">${{n.roles || '—'}}</td>
    </tr>`;
  }}).join('');

  // Обновяваме стрелките в заглавията
  document.querySelectorAll('#tbl-all thead th .sort-btn').forEach(btn => {{
    btn.classList.remove('asc','desc');
    if (btn.dataset.key === allSortKey) {{
      btn.classList.add(allSortDir === 1 ? 'asc' : 'desc');
    }}
  }});
}}

// Добавяме sort бутони в заглавията
const allHeaders = [
  ['#', null], ['Участник','label'], ['Група','group'],
  ['Person ID', null], ['ЕГН', null],
  ['Общо фирми','firms'], ['Активни','firms_active'], ['Заличени','firms_inactive'],
  ['% Заличени', null],
  ['НАП дълг (€)','nap'], ['НАП фирми','nap_firms'],
  ['Поръчки (€)','sigma'], ['Поръчки фирми','sigma_firms'],
  ['Еврофондове (€)','eu'],
  ['ДФЗ (€)','dfz'],
  ['Грантове (€)','grant'],
  ['Роли', null]
];

const thead = document.querySelector('#tbl-all thead tr');
thead.innerHTML = allHeaders.map(([label, key]) =>
  key
    ? `<th><span class="sort-btn" data-key="${{key}}">${{label}}</span></th>`
    : `<th>${{label}}</th>`
).join('');

document.querySelectorAll('#tbl-all thead .sort-btn').forEach(btn => {{
  btn.addEventListener('click', () => {{
    if (allSortKey === btn.dataset.key) {{
      allSortDir *= -1;
    }} else {{
      allSortKey = btn.dataset.key;
      allSortDir = btn.dataset.key === 'label' ? 1 : -1;
    }}
    renderAllTable();
  }});
}});

renderAllTable();
</script>
</body>
</html>"""

# ══════════════════════════════════════════════════════════════════════════════
# ЗАПИС
# ══════════════════════════════════════════════════════════════════════════════
with open(OUTPUT_HTML, 'w', encoding='utf-8') as f:
    f.write(html)

size_kb = len(html.encode('utf-8')) / 1024
log_section('ГОТОВО!')
log(f'  Файл : {OUTPUT_HTML}', BOLD)
log(f'  Размер: {size_kb:.0f} KB', GREEN)
log(f'  Отвори в браузър и натисни Ctrl+P → Save as PDF', CYAN)