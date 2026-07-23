# -*- coding: utf-8 -*-
"""
НАП ПРОВЕРКА – ВЕРСИЯ 2
СТЪПКИ:
  1. Зарежда opg.data.xlsx
  2. Изтрива дублиращите се ЕИК (пази реда с повече данни)
  3. Сортира по азбучен ред
  4. Записва почистения файл обратно в opg.data.xlsx
  5. Парсва dlazhnici.txt
  6. Кръстосва по ЕИК
  7. Записва opg.data.NAP.xlsx с форматиране + лист Топ длъжници
"""

import re, os, datetime
import pandas as pd
from openpyxl import load_workbook
from openpyxl.styles import PatternFill, Font, Alignment, Border, Side
from openpyxl.utils import get_column_letter

BASE_DIR      = r'C:\python apps\opg filter'
DEBTORS_FILE  = os.path.join(BASE_DIR, 'dlazhnici.txt')
INPUT_XLSX    = os.path.join(BASE_DIR, 'opg.data.xlsx')
OUTPUT_XLSX   = os.path.join(BASE_DIR, 'opg.data.NAP.xlsx')
LOG_FILE      = os.path.join(BASE_DIR, 'nap_check.log')

COLOR_DEBTOR='FFCCCC'; COLOR_NO_DEBTOR='CCFFCC'; COLOR_NO_EIK='FFF3CC'
COLOR_HDR_NEW='1F4E79'; COLOR_HDR_FONT='FFFFFF'

RESET="\033[0m"; BOLD="\033[1m"; RED="\033[91m"; GREEN="\033[92m"
YELLOW="\033[93m"; CYAN="\033[96m"; GREY="\033[90m"

_log_fh = open(LOG_FILE, 'a', encoding='utf-8')

def log(msg, color=RESET, prefix=''):
    ts = datetime.datetime.now().strftime('%H:%M:%S')
    print(f'{GREY}[{ts}]{RESET} {color}{prefix}{msg}{RESET}')
    _log_fh.write(f'[{ts}] {prefix}{msg}\n')
    _log_fh.flush()

def log_section(t):
    s='═'*65; log(s,CYAN); log(f'  {t}',CYAN+BOLD); log(s,CYAN)

def log_debtor(eik, name, slv, seur, td, date):
    log(f'  💰 ДЛЪЖНИК: {name[:45]}', RED+BOLD)
    log(f'     ЕИК={eik}  |  {slv:>12,.2f} лв  /  {seur:>12,.2f} €', RED)
    log(f'     ТД: {td}  |  В списъка от: {date}', GREY)

# ══ СТЪПКА 1 – ЗАРЕЖДАНЕ И ПОЧИСТВАНЕ ═══════════════════════════════════════
log_section('НАП ПРОВЕРКА – СТАРТ')
log(f'Старт: {datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")}', BOLD)
log(f'\n[1/5] Зареждане на {INPUT_XLSX} ...', CYAN+BOLD)

df = pd.read_excel(INPUT_XLSX, dtype={'ЕИК': str}, engine='openpyxl')
df['ЕИК'] = df['ЕИК'].astype(str).str.strip().str.replace(r'\.0$', '', regex=True)
log(f'  Заредени редове: {len(df):,}', BOLD)

# Намираме дублиращите се ЕИК
def count_data(row):
    c=0
    for col in row.index:
        if ' ime' in col or ' ЕГН' in col:
            v=str(row[col]).strip()
            if v and v not in ('nan','None',''): c+=1
    return c

dup_eiks = set(df[df.duplicated(subset=['ЕИК'], keep=False)]['ЕИК'].unique())
rows_to_drop = []

if dup_eiks:
    log(f'  Намерени {len(dup_eiks)} ЕИК с дубликати', YELLOW)
    for eik in dup_eiks:
        grp = df[df['ЕИК']==eik].copy()
        grp['_sc'] = grp.apply(count_data, axis=1)
        grp['_md'] = grp.get('Дубликат','').astype(str).str.strip()=='ДА'
        grp = grp.sort_values(['_md','_sc'], ascending=[True,False])
        kept = str(grp.iloc[0]['Фирма'])
        for drop_idx in grp.index[1:]:
            drop_name = str(df.loc[drop_idx,'Фирма'])
            log(f'  ✖ ДУБЛИКАТ изтрит: {drop_name[:40]} (ЕИК={eik}) → запазен: {kept[:35]}', YELLOW)
            rows_to_drop.append(drop_idx)
    df = df.drop(index=rows_to_drop).reset_index(drop=True)
    log(f'  Изтрити: {len(rows_to_drop)} реда', YELLOW)
else:
    log('  Няма дублиращи се ЕИК', GREEN)

# Сортиране
df['_sk'] = df['Фирма'].astype(str).str.strip().str.upper()
df = df.sort_values('_sk').drop(columns=['_sk']).reset_index(drop=True)
log(f'  ✔ Сортирано по азбучен ред', GREEN)

# Записваме почистения файл (без техническите колони)
drop_tech = [c for c in ['Processed','Depth','Дубликат'] if c in df.columns]
df.drop(columns=drop_tech, errors='ignore').to_excel(INPUT_XLSX, index=False, engine='openpyxl')
log(f'  ✔ opg.data.xlsx обновен: {len(df):,} фирми', GREEN+BOLD)

# ══ СТЪПКА 2 – ПАРСВАНЕ НА dlazhnici.txt ════════════════════════════════════
log_section('[2/5] ПАРСВАНЕ НА dlazhnici.txt')

debtors={}
with open(DEBTORS_FILE,'r',encoding='utf-8') as f: raw=f.read()
blocks=[b.strip() for b in re.split(r'\n\s*\n',raw) if b.strip()]
parsed=skipped=0

def parse_amount(s):
    try: return float(str(s).replace(',','').replace(' ','').strip())
    except: return 0.0

for block in blocks:
    lines={}
    for line in block.splitlines():
        if ':' in line:
            p=line.split(':',1); lines[p[0].strip()]=p[1].strip()
    eik=lines.get('ЕИК','').strip()
    if not eik or not eik.isdigit(): skipped+=1; continue
    debtors[eik]={
        'td':      lines.get('Име на ТД',''),
        'name':    lines.get('Наименование',''),
        'sum_lv':  parse_amount(lines.get('Сума на задължения в лева','')),
        'sum_eur': parse_amount(lines.get('Сума на задължения в евро','')),
        'date':    lines.get('Дата, през която длъжника е добавен в списъка',''),
    }
    parsed+=1

log(f'  ✔ Заредени длъжници : {parsed:,}', GREEN+BOLD)
log(f'  ⚠ Пропуснати блокове: {skipped}', YELLOW if skipped else GREY)

# ══ СТЪПКА 3 – КРЪСТОСВАНЕ ═══════════════════════════════════════════════════
log_section('[3/5] КРЪСТОСВАНЕ ПО ЕИК')

matches=no_matches=no_eik=0
total_lv=total_eur=0.0
dc=[]; lv=[]; eu=[]; td=[]; dt=[]

for _,row in df.iterrows():
    eik=str(row.get('ЕИК','')).strip()
    if not eik or eik in ('nan','','None'):
        dc.append('НЯМА ЕИК'); lv.append(None); eu.append(None)
        td.append(''); dt.append(''); no_eik+=1; continue
    if eik in debtors:
        d=debtors[eik]
        dc.append('ДА'); lv.append(d['sum_lv']); eu.append(d['sum_eur'])
        td.append(d['td']); dt.append(d['date'])
        matches+=1; total_lv+=d['sum_lv']; total_eur+=d['sum_eur']
        log_debtor(eik, str(row.get('Фирма','')), d['sum_lv'], d['sum_eur'], d['td'], d['date'])
    else:
        dc.append('НЕ'); lv.append(None); eu.append(None)
        td.append(''); dt.append(''); no_matches+=1

df['Длъжник към НАП']           = dc
df['НАП сума (лв)']             = lv
df['НАП сума (евро)']           = eu
df['НАП териториална дирекция'] = td
df['НАП дата в списъка']        = dt

log(f'\n  ✔ Длъжници : {matches:,}  ({matches/max(len(df),1)*100:.1f}%)', RED+BOLD)
log(f'  ✔ Чисти    : {no_matches:,}', GREEN)
log(f'  ⚠ Без ЕИК  : {no_eik:,}', YELLOW if no_eik else GREY)
log(f'  💰 Общо (лв): {total_lv:>15,.2f}', RED+BOLD)
log(f'  💰 Общо (€) : {total_eur:>15,.2f}', RED+BOLD)

# ══ СТЪПКА 4 – EXCEL С ФОРМАТИРАНЕ ══════════════════════════════════════════
log_section(f'[4/5] ЗАПИС НА {OUTPUT_XLSX}')

drop_tech2=[c for c in ['Processed','Depth','Дубликат'] if c in df.columns]
df_out=df.drop(columns=drop_tech2, errors='ignore')
df_out.to_excel(OUTPUT_XLSX, index=False, engine='openpyxl')

wb=load_workbook(OUTPUT_XLSX); ws=wb.active
hdr=[cell.value for cell in ws[1]]

def gc(name):
    try: return hdr.index(name)+1
    except: return None

col_dlajnik=gc('Длъжник към НАП'); col_slv=gc('НАП сума (лв)')
col_seur=gc('НАП сума (евро)'); col_td=gc('НАП териториална дирекция')
col_date_c=gc('НАП дата в списъка'); col_firma=gc('Фирма'); col_eik=gc('ЕИК')
new_cols=[c for c in [col_dlajnik,col_slv,col_seur,col_td,col_date_c] if c]

fill_yes=PatternFill('solid',start_color=COLOR_DEBTOR)
fill_no=PatternFill('solid',start_color=COLOR_NO_DEBTOR)
fill_nei=PatternFill('solid',start_color=COLOR_NO_EIK)
fill_hdr=PatternFill('solid',start_color=COLOR_HDR_NEW)
fh=Font(bold=True,color=COLOR_HDR_FONT,name='Calibri',size=10)
fy=Font(bold=True,color='CC0000',name='Calibri',size=10)
fn_=Font(bold=True,color='006400',name='Calibri',size=10)
fn=Font(name='Calibri',size=10)
ac=Alignment(horizontal='center',vertical='center')
al=Alignment(horizontal='left',vertical='center')
ar=Alignment(horizontal='right',vertical='center')
thin=Border(left=Side(style='thin'),right=Side(style='thin'),
            top=Side(style='thin'),bottom=Side(style='thin'))

col_w={col_dlajnik:18,col_slv:22,col_seur:22,col_td:24,col_date_c:24}
for ci in new_cols:
    c=ws.cell(row=1,column=ci)
    c.fill=fill_hdr; c.font=fh; c.alignment=ac
    ws.column_dimensions[get_column_letter(ci)].width=col_w.get(ci,18)
if col_firma: ws.column_dimensions[get_column_letter(col_firma)].width=45
if col_eik:   ws.column_dimensions[get_column_letter(col_eik)].width=14

for ri in range(2,ws.max_row+1):
    if not col_dlajnik: continue
    sc=ws.cell(row=ri,column=col_dlajnik); st=sc.value
    if st=='ДА':   rf=fill_yes; sc.font=fy
    elif st=='НЕ': rf=fill_no;  sc.font=fn_
    elif st=='НЯМА ЕИК': rf=fill_nei; sc.font=fn
    else: rf=None; sc.font=fn
    sc.alignment=ac
    for ci in new_cols:
        c=ws.cell(row=ri,column=ci)
        if rf: c.fill=rf
        c.border=thin; c.alignment=ac; c.font=fn
    for ci in [c for c in [col_slv,col_seur] if c]:
        c=ws.cell(row=ri,column=ci)
        if c.value is not None: c.number_format='#,##0.00'; c.alignment=ar

ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions

# Метаданни
ws_m=wb.create_sheet('Метаданни')
meta=[
    ('Генерирано на:',    datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')),
    ('Входен файл:',      INPUT_XLSX),
    ('НАП файл:',         DEBTORS_FILE),
    ('Фирми:',            len(df_out)),
    ('Изтрити дубликати:',len(rows_to_drop)),
    ('Длъжници (ДА):',    matches),
    ('Без задължения:',   no_matches),
    ('Без ЕИК:',          no_eik),
    ('Общо дълг (лв):',   f'{total_lv:,.2f}'),
    ('Общо дълг (€):',    f'{total_eur:,.2f}'),
    ('Покритие:',         f'{matches/max(len(df),1)*100:.1f}%'),
]
for ri,(lab,val) in enumerate(meta,1):
    ws_m.cell(ri,1).value=lab; ws_m.cell(ri,1).font=Font(bold=True,name='Calibri')
    ws_m.cell(ri,2).value=val; ws_m.cell(ri,2).font=Font(name='Calibri')
ws_m.column_dimensions['A'].width=35; ws_m.column_dimensions['B'].width=45

# Топ длъжници
ws_t=wb.create_sheet('Топ длъжници')
top=df_out[df_out['Длъжник към НАП']=='ДА'].copy().sort_values('НАП сума (лв)',ascending=False)
hdrs_t=['Фирма','ЕИК','Статус','НАП сума (лв)','НАП сума (евро)','НАП ТД','В списъка от']
for ci,h in enumerate(hdrs_t,1):
    c=ws_t.cell(1,ci); c.value=h; c.fill=fill_hdr; c.font=fh; c.alignment=ac
for ri,(_,row) in enumerate(top.iterrows(),2):
    vals=[str(row.get('Фирма','')),str(row.get('ЕИК','')),str(row.get('Статус','')),
          row.get('НАП сума (лв)'),row.get('НАП сума (евро)'),
          str(row.get('НАП териториална дирекция','')),str(row.get('НАП дата в списъка',''))]
    for ci,val in enumerate(vals,1):
        c=ws_t.cell(ri,ci); c.fill=fill_yes; c.border=thin
        c.font=Font(name='Calibri',size=10,bold=ci in(4,5),color='CC0000' if ci in(4,5) else '000000')
        if ci in(4,5):
            try: c.value=float(val); c.number_format='#,##0.00'; c.alignment=ar
            except: c.value=val; c.alignment=al
        else:
            c.value=val; c.alignment=al
ws_t.column_dimensions['A'].width=45; ws_t.column_dimensions['B'].width=14
ws_t.column_dimensions['C'].width=20; ws_t.column_dimensions['D'].width=18
ws_t.column_dimensions['E'].width=18; ws_t.column_dimensions['F'].width=22
ws_t.column_dimensions['G'].width=18; ws_t.freeze_panes='A2'

wb.save(OUTPUT_XLSX)
log(f'  ✔ Excel записан: {OUTPUT_XLSX}', GREEN+BOLD)
log(f'  ✔ Лист „Топ длъжници": {len(top)} фирми', GREEN)

# ══ ФИНАЛЕН ОТЧЕТ ════════════════════════════════════════════════════════════
log_section('[5/5] ГОТОВО!')
log(f'  Фирми в базата   : {len(df_out):,}',                      BOLD)
log(f'  Длъжници към НАП : {matches:,}  ({matches/max(len(df),1)*100:.1f}%)', RED+BOLD)
log(f'  Без задължения   : {no_matches:,}',                       GREEN)
log(f'  Общ дълг (лв)    : {total_lv:>15,.2f}',                  RED+BOLD)
log(f'  Общ дълг (€)     : {total_eur:>15,.2f}',                 RED+BOLD)
log(f'  Изходен файл     : {OUTPUT_XLSX}',                        BOLD)
_log_fh.close()